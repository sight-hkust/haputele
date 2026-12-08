"""Phase 0 spike (#212): what Kratos does when the after-password webhook
fails, with the password already saved (plan §5.1, D26).

For each case, browser A changes the password in the settings flow while
browser B stays signed in, then we look at what A was told, whether the new
password works, whether B was signed out, and what the webhook received.
Then the same for a recovery code (the invite path). Standard library only;
see compose.yml for how to start the stack.
"""
import http.cookiejar
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.request

KRATOS = os.environ.get("KRATOS_PUBLIC", "http://localhost:8080/.ory/kratos/public")
ADMIN = "http://localhost:4434"
HOOK = "http://localhost:8099"
PROJECT = os.environ.get("COMPOSE_PROJECT_NAME", "haputele-spike")
# Kratos retries a failing webhook for a few seconds, also when the hook is
# asynchronous, so the receiver is read only after this many seconds.
SETTLE = 8
RUN = secrets.token_hex(3)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def browser():
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect)


plain = urllib.request.build_opener(NoRedirect)


def call(opener, method, url, body=None):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        resp = opener.open(urllib.request.Request(url, data=data, method=method, headers=headers))
    except urllib.error.HTTPError as err:
        resp = err
    raw = resp.read()
    try:
        return resp.status, json.loads(raw) if raw else None
    except ValueError:
        return resp.status, raw.decode(errors="replace")


def csrf_of(flow):
    return next(n["attributes"]["value"] for n in flow["ui"]["nodes"]
                if n["attributes"].get("name") == "csrf_token")


def messages(payload):
    found = [m["text"] for m in ((payload or {}).get("ui") or {}).get("messages") or []]
    for node in ((payload or {}).get("ui") or {}).get("nodes") or []:
        found += [m["text"] for m in node.get("messages") or []]
    if isinstance(payload, dict) and "error" in payload:
        found.append(payload["error"].get("reason") or payload["error"].get("message"))
    return found


def login(email, password):
    b = browser()
    _, flow = call(b, "GET", f"{KRATOS}/self-service/login/browser")
    status, _ = call(b, "POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
        "method": "password", "identifier": email, "password": password,
        "csrf_token": csrf_of(flow)})
    return b if status == 200 else None


def signed_in(b):
    # whoami isn't proxied in production; the spike reaches Kratos directly.
    status, _ = call(b, "GET", "http://localhost:4433/sessions/whoami")
    return status == 200


def hook_mode(status):
    call(plain, "POST", f"{HOOK}/mode", {"status": status})


def hook_calls(identity_id):
    """What the receiver got for one identity: attempts, timing, answers."""
    time.sleep(SETTLE)
    calls = [c for c in call(plain, "GET", f"{HOOK}/")[1] or []
             if (c.get("body") or {}).get("identity_id") == identity_id]
    if not calls:
        return "nothing"
    start = calls[0]["at"]
    events = sorted({c["body"]["event"] for c in calls})
    timing = ", ".join(f"+{c['at'] - start:.1f}s" for c in calls)
    answers = sorted({c["answered"] for c in calls})
    secret_ok = all(c["secret"] == "spike-secret" for c in calls)
    return f"{len(calls)} call(s) at {timing}; events {events}; answered {answers}; secret header ok: {secret_ok}"


def receiver(running):
    subprocess.run(["docker", "compose", "-p", PROJECT, "start" if running else "stop",
                    "hook"], check=True, capture_output=True)


def settings_case(label, mode):
    email = f"hook.{label}+{RUN}@example.org"
    old, new = "first-passphrase-0001", "second-passphrase-0002"
    status, ident = call(plain, "POST", f"{ADMIN}/admin/identities", {
        "schema_id": "staff", "traits": {"email": email},
        "credentials": {"password": {"config": {"password": old}}}})
    assert status == 201, ident
    a, b = login(email, old), login(email, old)
    assert a and b
    if mode == "unreachable":
        receiver(False)
    else:
        hook_mode(mode)
    _, flow = call(a, "GET", f"{KRATOS}/self-service/settings/browser")
    status, result = call(a, "POST", f"{KRATOS}/self-service/settings?flow={flow['id']}", {
        "method": "password", "password": new, "csrf_token": csrf_of(flow)})
    if mode == "unreachable":
        receiver(True)  # late retries, if any, reach the restarted receiver
    calls = hook_calls(ident["id"])
    print(f"\n== settings, webhook {mode}")
    print(f"   A was told:          HTTP {status}, state={(result or {}).get('state')}, {messages(result)}")
    print(f"   new password works:  {login(email, new) is not None}")
    print(f"   old password works:  {login(email, old) is not None}")
    print(f"   A still signed in:   {signed_in(a)}")
    print(f"   B still signed in:   {signed_in(b)}")
    print(f"   webhook got:         {calls}")
    return ident["id"]


def recovery_case(mode):
    email = f"hook.recovery.{mode}+{RUN}@example.org"
    status, ident = call(plain, "POST", f"{ADMIN}/admin/identities", {
        "schema_id": "staff", "traits": {"email": email}})
    assert status == 201, ident
    status, rc = call(plain, "POST", f"{ADMIN}/admin/recovery/code", {"identity_id": ident["id"]})
    flow_id = rc["recovery_link"].split("flow=")[1].split("&")[0]
    if mode == "unreachable":
        receiver(False)
    else:
        hook_mode(mode)
    u = browser()
    status, result = call(u, "POST", f"{KRATOS}/self-service/recovery?flow={flow_id}",
                          {"method": "code", "code": rc["recovery_code"]})
    if mode == "unreachable":
        receiver(True)
    calls = hook_calls(ident["id"])
    print(f"\n== recovery code, webhook {mode}")
    print(f"   user was told:       HTTP {status}, redirect={(result or {}).get('redirect_browser_to', '')[:50]}, {messages(result)}")
    print(f"   user signed in:      {signed_in(u)}")
    print(f"   webhook got:         {calls}")


for case in (200, 500, "unreachable"):
    settings_case(str(case), case)
for case in (200, 500):
    recovery_case(case)
