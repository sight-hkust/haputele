"""End-to-end smoke test of the dev Ory stack (Kratos + Hydra + Mailpit).

Exercises the design in docs/ory-auth-migration.md without any UI or app code:
  app -> Hydra /oauth2/auth -> /login?login_challenge -> Kratos login flow
  (email + password) -> Hydra consent -> code ->
  token endpoint -> ID token whose `sub` is the Kratos identity id,
  then RP-initiated logout through Hydra ending the Kratos session.
Also covers case-insensitive email login and uniqueness, disabled
verification, recovery by code via Mailpit, and setup codes (admin recovery
codes) for an invitee and for staff with a placeholder address. Admins never
set passwords.

Run against the dev stack (safe to rerun; every run uses fresh addresses and
its own OAuth2 client, `haputele-smoke`):
    docker compose --profile ory up -d --wait kratos hydra
    python3 ory/smoke.py       # standard library only
"""

import base64
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

# The public URLs can be overridden, to run the same checks through a proxy
# (see ory/spikes/subpath). The *_BACKCHANNEL URLs are for calls the app makes
# server to server, which never go through the browser's proxy: Hydra's token
# endpoint, and Kratos API flows.
KRATOS_PUBLIC = os.environ.get("KRATOS_PUBLIC", "http://localhost:4433")
KRATOS_BACKCHANNEL = os.environ.get("KRATOS_BACKCHANNEL", KRATOS_PUBLIC)
HYDRA_PUBLIC = os.environ.get("HYDRA_PUBLIC", "http://localhost:4444")
HYDRA_BACKCHANNEL = os.environ.get("HYDRA_BACKCHANNEL", HYDRA_PUBLIC)
# Debug ports that docker-compose.yml lets you move.
KRATOS_ADMIN = f"http://localhost:{os.environ.get('KRATOS_ADMIN_PORT', '4434')}"
HYDRA_ADMIN = f"http://localhost:{os.environ.get('HYDRA_ADMIN_PORT', '4445')}"
MAILPIT = f"http://localhost:{os.environ.get('MAILPIT_PORT', '8025')}"
# The app's origin, where Kratos and Hydra send the browser: dev's frontend,
# or the production origin in the deploy rehearsal (#237).
APP = os.environ.get("APP", "http://localhost:3000")
REDIRECT_URI = f"{APP}/api/auth/callback"
RUN = secrets.token_hex(3)
CLIENT_ID = "haputele-smoke"
USERNAME, PASSWORD = "dr.smoke", "correct-horse-battery-staple"
EMAIL = f"Dr.Smoke+{RUN}@Example.org"
INVITEE = f"hw.invitee+{RUN}@example.org"
UNKNOWN = f"nobody+{RUN}@example.org"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


jar = http.cookiejar.CookieJar()
browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)
plain = urllib.request.build_opener(NoRedirect)


def call(opener, method, url, body=None, headers=None, form=False):
    headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        resp = opener.open(req)
    except urllib.error.HTTPError as err:
        resp = err
    raw = resp.read()
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = raw.decode(errors="replace")
    return resp.status, resp.headers, payload


def check(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail else ""))
    if not ok:
        raise SystemExit(1)


def csrf_of(flow):
    return next(n["attributes"]["value"] for n in flow["ui"]["nodes"]
                if n["attributes"].get("name") == "csrf_token")


# 1. Admin-create an identity with a password, as the app's account forms will.
status, _, ident = call(plain, "POST", f"{KRATOS_ADMIN}/admin/identities", {
    "schema_id": "staff",
    "traits": {"email": EMAIL},
    "credentials": {"password": {"config": {"password": PASSWORD}}},
})
check("admin creates an identity with a password", status == 201, f"status {status}")
identity_id = ident["id"]
print(f"      stored identifier: {ident['credentials']['password']['identifiers']}")
check("identity has no verifiable addresses (verification disabled)", not ident.get("verifiable_addresses"))
_, _, vflow = call(plain, "GET", f"{KRATOS_BACKCHANNEL}/self-service/verification/api")
check("verification flow is disabled", (vflow or {}).get("error", {}).get("code") in (400, 404),
      f"{(vflow or {}).get('error', {}).get('reason', vflow)}"[:90])

# 1b. Email uniqueness is case-insensitive.
status, _, _ = call(plain, "POST", f"{KRATOS_ADMIN}/admin/identities", {
    "schema_id": "staff", "traits": {"email": EMAIL.upper()}})
check("second identity with the same email in another case is rejected", status == 409, f"status {status}")

# 2. Register a first-party-style OAuth2 client, asking for a static client_id.
call(plain, "DELETE", f"{HYDRA_ADMIN}/admin/clients/{CLIENT_ID}")  # from a previous run
status, _, client = call(plain, "POST", f"{HYDRA_ADMIN}/admin/clients", {
    "client_id": CLIENT_ID,
    "client_name": "HapuTele",
    "grant_types": ["authorization_code"],
    "response_types": ["code"],
    "scope": "openid",
    "redirect_uris": [REDIRECT_URI],
    "post_logout_redirect_uris": [f"{APP}/login"],
    "token_endpoint_auth_method": "client_secret_basic",
    "skip_consent": True,
    "skip_logout_consent": True,
})
check("create OAuth2 client", status == 201, f"status {status}")
client_id, client_secret = client["client_id"], client["client_secret"]
check("static client_id honoured", client_id == CLIENT_ID, client_id)

# 3. App starts an authorization-code + PKCE request at Hydra.
verifier = secrets.token_urlsafe(48)
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
state, nonce = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
auth_url = f"{HYDRA_PUBLIC}/oauth2/auth?" + urllib.parse.urlencode({
    "client_id": client_id, "response_type": "code", "scope": "openid",
    "redirect_uri": REDIRECT_URI, "state": state, "nonce": nonce,
    "code_challenge": challenge, "code_challenge_method": "S256",
})
status, headers, _ = call(browser, "GET", auth_url)
location = headers.get("Location", "")
check("Hydra redirects to the frontend login page", location.startswith(f"{APP}/login?login_challenge="), location[:60])
login_challenge = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)["login_challenge"][0]

# 4. The login page starts a Kratos browser login flow bound to the challenge.
status, _, flow = call(browser, "GET", f"{KRATOS_PUBLIC}/self-service/login/browser?login_challenge={login_challenge}")
check("Kratos login flow created with login_challenge", status == 200 and flow.get("oauth2_login_challenge") == login_challenge, f"status {status}")
# The page re-fetches the flow by id when it renders /login?flow=.
status, _, refetched = call(browser, "GET", f"{KRATOS_PUBLIC}/self-service/login/flows?id={flow['id']}")
check("login flow can be fetched by id", status == 200 and refetched["id"] == flow["id"], f"status {status}")

# 5. Submit the email (different case) + password.
status, _, result = call(browser, "POST", f"{KRATOS_PUBLIC}/self-service/login?flow={flow['id']}", {
    "method": "password", "identifier": EMAIL.upper(), "password": PASSWORD, "csrf_token": csrf_of(flow),
})
redirect = (result or {}).get("redirect_browser_to") or ""
check("Kratos accepts the password + uppercase email, hands back to Hydra",
      redirect.startswith(f"{HYDRA_PUBLIC}/oauth2/auth") and "login_verifier=" in redirect, f"status {status}")

# 6. Follow Hydra's redirects until it reaches the app callback (consent skipped).
url = redirect
for _ in range(5):
    status, headers, body = call(browser, "GET", url)
    url = headers.get("Location", "")
    print(f"      hop: {status} -> {url[:110]}")
    if not url.startswith(HYDRA_PUBLIC):
        break

# 6b. Hydra still calls the consent endpoint; the consent app auto-accepts
#     for skip_consent clients and can inject custom ID-token claims. Hydra
#     sends it to the app's handler (GET /auth/consent), which isn't running
#     here, so the smoke test answers as the handler does.
if url.startswith(f"{APP}/api/auth/consent"):
    consent_challenge = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["consent_challenge"][0]
    q = urllib.parse.urlencode({"consent_challenge": consent_challenge})
    status, _, creq = call(plain, "GET", f"{HYDRA_ADMIN}/admin/oauth2/auth/requests/consent?{q}")
    print(f"      consent request: skip={creq['skip']} client.skip_consent={creq['client'].get('skip_consent')} "
          f"subject_is_identity={creq['subject'] == identity_id}")
    status, _, accepted = call(plain, "PUT", f"{HYDRA_ADMIN}/admin/oauth2/auth/requests/consent/accept?{q}", {
        "grant_scope": creq["requested_scope"],
        "grant_access_token_audience": creq["requested_access_token_audience"],
        "session": {"id_token": {"preferred_username": USERNAME}},
    })
    check("consent auto-accepted via admin API", status == 200, f"status {status}")
    url = accepted["redirect_to"]
    for _ in range(5):
        status, headers, _ = call(browser, "GET", url)
        url = headers.get("Location", "")
        print(f"      hop: {status} -> {url[:110]}")
        if not url.startswith(HYDRA_PUBLIC):
            break
check("Hydra redirects to the app callback with a code", url.startswith(REDIRECT_URI), url[:70])
params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
check("state round-trips", params.get("state") == [state])

# 7. Back-channel code exchange.
basic = base64.b64encode(f"{urllib.parse.quote(client_id)}:{urllib.parse.quote(client_secret)}".encode()).decode()
status, _, tokens = call(plain, "POST", f"{HYDRA_BACKCHANNEL}/oauth2/token", {
    "grant_type": "authorization_code", "code": params["code"][0],
    "redirect_uri": REDIRECT_URI, "code_verifier": verifier,
}, headers={"Authorization": f"Basic {basic}"}, form=True)
check("token exchange returns id_token and no refresh_token (openid only)", status == 200 and "id_token" in tokens and "refresh_token" not in tokens, f"status {status}")
claims = json.loads(base64.urlsafe_b64decode(tokens["id_token"].split(".")[1] + "=="))
check("ID token sub is the Kratos identity id", claims["sub"] == identity_id)
check("ID token iss/aud/nonce", claims["iss"] == f"{HYDRA_PUBLIC}/" and client_id in claims["aud"] and claims["nonce"] == nonce)
print(f"      id_token claims: {sorted(claims)}; preferred_username={claims.get('preferred_username')!r}")

# 8. Recovery code mail: sent for the known address, not for an unknown one.
def mail_for(address):
    _, _, inbox = call(plain, "GET", f"{MAILPIT}/api/v1/messages")
    return [m for m in inbox["messages"] if any(t["Address"].lower() == address.lower() for t in m["To"])]


def code_in(message):
    _, _, full = call(plain, "GET", f"{MAILPIT}/api/v1/message/{message['ID']}")
    return re.search(r"\b(\d{6})\b", full["Text"]).group(1)


flows = {}
for address in (EMAIL.upper(), UNKNOWN):
    _, _, rflow = call(plain, "GET", f"{KRATOS_BACKCHANNEL}/self-service/recovery/api")
    status, _, _ = call(plain, "POST", f"{KRATOS_BACKCHANNEL}/self-service/recovery?flow={rflow['id']}",
                        {"method": "code", "email": address})
    check(f"recovery request accepted for {address}", status == 200, f"status {status}")
    flows[address] = rflow["id"]
time.sleep(6)  # courier polls the queue
check("recovery code mailed to the known address (requested in upper case)", len(mail_for(EMAIL)) == 1)
check("nothing mailed to the unknown address", not mail_for(UNKNOWN))

# 9. RP-initiated logout through Hydra also ends the Kratos session.
def active_kratos_sessions():
    _, _, sessions = call(plain, "GET", f"{KRATOS_ADMIN}/admin/identities/{identity_id}/sessions?active=true")
    return len(sessions or [])

check("Kratos session active before logout", active_kratos_sessions() >= 1)
url = f"{HYDRA_PUBLIC}/oauth2/sessions/logout?" + urllib.parse.urlencode({
    "id_token_hint": tokens["id_token"], "post_logout_redirect_uri": f"{APP}/login", "state": "bye"})
for _ in range(6):
    status, headers, _ = call(browser, "GET", url)
    url = headers.get("Location", "")
    print(f"      logout hop: {status} -> {url[:100]}")
    if url.startswith(f"{APP}/api/auth/logout/challenge"):
        challenge = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["logout_challenge"][0]
        q = urllib.parse.urlencode({"logout_challenge": challenge})
        _, _, lreq = call(plain, "GET", f"{HYDRA_ADMIN}/admin/oauth2/auth/requests/logout?{q}")
        print(f"      logout request: rp_initiated={lreq.get('rp_initiated')} client={(lreq.get('client') or {}).get('client_id')}")
        status, _, accepted = call(plain, "PUT", f"{HYDRA_ADMIN}/admin/oauth2/auth/requests/logout/accept?{q}")
        check("logout accepted via admin API", status == 200, f"status {status}")
        url = accepted["redirect_to"]
        continue
    if not url.startswith(HYDRA_PUBLIC):
        break
check("logout ends at post_logout_redirect_uri", url.startswith(f"{APP}/login"), url[:80])
time.sleep(1)
check("Kratos session revoked by Hydra logout", active_kratos_sessions() == 0)
# 9b. Complete the recovery requested in step 8 (after logout, so its
#     revoke_active_sessions hook doesn't interfere with step 9).
status, _, done = call(plain, "POST", f"{KRATOS_PUBLIC}/self-service/recovery?flow={flows[EMAIL.upper()]}",
                       {"method": "code", "code": code_in(mail_for(EMAIL)[0])})
target = (done or {}).get("redirect_browser_to") or ""
print(f"      recovery submit: status {status}, redirect_browser_to={target[:70]}")
check("recovery code is accepted and leads to the settings flow", target.startswith(f"{APP}/settings?flow="))

# 10. Admin-created account with no password: a setup code (an admin
#     recovery code, emailed by the app) lets the user choose one in Kratos.
#     Nothing checks verification.
status, _, inv = call(plain, "POST", f"{KRATOS_ADMIN}/admin/identities", {
    "schema_id": "staff", "traits": {"email": INVITEE}})
check("create password-less identity for an invitee", status == 201, f"status {status}")
status, _, rc = call(plain, "POST", f"{KRATOS_ADMIN}/admin/recovery/code", {"identity_id": inv["id"], "expires_in": "24h"})
check("setup code issued", status == 201 and rc.get("recovery_code"), f"status {status}")
check("setup link opens the frontend recovery page", rc["recovery_link"].startswith(f"{APP}/recovery?flow="), rc["recovery_link"][:60])
flow_id = urllib.parse.parse_qs(urllib.parse.urlparse(rc["recovery_link"]).query)["flow"][0]
ijar = http.cookiejar.CookieJar()
invitee = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(ijar), NoRedirect)
_, _, rflow = call(invitee, "GET", f"{KRATOS_PUBLIC}/self-service/recovery/flows?id={flow_id}")
status, _, done = call(invitee, "POST", f"{KRATOS_PUBLIC}/self-service/recovery?flow={flow_id}",
                       {"method": "code", "code": rc["recovery_code"]})
settings_url = (done or {}).get("redirect_browser_to") or ""
check("setup code leads to the settings flow",
      settings_url.startswith(f"{APP}/settings"), f"status {status}")

# 10b. The settings page sets the password, using the session the code gave.
settings_id = urllib.parse.parse_qs(urllib.parse.urlparse(settings_url).query)["flow"][0]
status, _, sflow = call(invitee, "GET", f"{KRATOS_PUBLIC}/self-service/settings/flows?id={settings_id}")
check("settings flow can be fetched by id", status == 200 and sflow["id"] == settings_id, f"status {status}")
INVITEE_PASSWORD = "invitee-chose-this-passphrase"
status, _, saved = call(invitee, "POST", f"{KRATOS_PUBLIC}/self-service/settings?flow={settings_id}", {
    "method": "password", "password": INVITEE_PASSWORD, "csrf_token": csrf_of(sflow)})
check("invitee sets a password in the settings flow", status == 200 and saved.get("state") == "success", f"status {status}")
nb2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect)
_, _, lf = call(nb2, "GET", f"{KRATOS_PUBLIC}/self-service/login/browser")
status, _, _ = call(nb2, "POST", f"{KRATOS_PUBLIC}/self-service/login?flow={lf['id']}", {
    "method": "password", "identifier": INVITEE, "password": INVITEE_PASSWORD, "csrf_token": csrf_of(lf)})
check("invitee signs in with the password they set", status == 200, f"status {status}")

# 11. Staff with no mailbox: the admin hands the setup code over in person,
#     and nothing is mailed to the placeholder address.
NOMAIL = f"nimal.hw+{RUN}@haputele.local"
status, _, nm = call(plain, "POST", f"{KRATOS_ADMIN}/admin/identities", {
    "schema_id": "staff", "traits": {"email": NOMAIL}})
check("admin creates an account with a placeholder email and no password", status == 201, f"status {status}")
_, _, rc = call(plain, "POST", f"{KRATOS_ADMIN}/admin/recovery/code", {"identity_id": nm["id"], "expires_in": "24h"})
flow_id = urllib.parse.parse_qs(urllib.parse.urlparse(rc["recovery_link"]).query)["flow"][0]
nb = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect)
call(nb, "GET", f"{KRATOS_PUBLIC}/self-service/recovery/flows?id={flow_id}")
_, _, done = call(nb, "POST", f"{KRATOS_PUBLIC}/self-service/recovery?flow={flow_id}",
                  {"method": "code", "code": rc["recovery_code"]})
settings_id = urllib.parse.parse_qs(urllib.parse.urlparse((done or {}).get("redirect_browser_to") or "").query)["flow"][0]
_, _, sflow = call(nb, "GET", f"{KRATOS_PUBLIC}/self-service/settings/flows?id={settings_id}")
status, _, saved = call(nb, "POST", f"{KRATOS_PUBLIC}/self-service/settings?flow={settings_id}", {
    "method": "password", "password": "nimal-chose-this-passphrase", "csrf_token": csrf_of(sflow)})
check("the staff member chooses a password with the code", status == 200 and saved.get("state") == "success",
      f"status {status}")
nb = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect)
_, _, lf = call(nb, "GET", f"{KRATOS_PUBLIC}/self-service/login/browser")
status, _, _ = call(nb, "POST", f"{KRATOS_PUBLIC}/self-service/login?flow={lf['id']}", {
    "method": "password", "identifier": NOMAIL, "password": "nimal-chose-this-passphrase", "csrf_token": csrf_of(lf)})
check("and signs in with it", status == 200, f"status {status}")
check("nothing was mailed to the placeholder address", not mail_for(NOMAIL))

print("ALL CHECKS PASSED")
