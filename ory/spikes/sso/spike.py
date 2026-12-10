"""SSO-1 spike: what Kratos OSS v26.2.0's OIDC method does for HapuTele (plan §9).

Runs inside compose.yml's network (see there). Plays the browser, the app's
login and settings pages and its consent handler; the mock IdP signs in
whatever subject it's given. Prints PASS/FAIL for what the plan assumes and
NOTE for what it doesn't say. Standard library only.
"""
import base64
import hashlib
import http.cookiejar
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

KRATOS, KRATOS_ADMIN = "http://kratos:4433", "http://kratos:4434"
HYDRA, HYDRA_ADMIN = "http://hydra:4444", "http://hydra:4445"
APP = "http://app.test"
RUN = secrets.token_hex(3)
EMAIL_A, PASSWORD_A = f"a+{RUN}@clinic.example", "a-long-enough-password-1"
SUBJECT_A, SUBJECT_B = f"subject-a-{RUN}", f"subject-b-{RUN}"
FAILED = []


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Browser:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), NoRedirect)

    def call(self, method, url, body=None, form=False, accept_json=True, headers=None):
        headers = dict(headers or {})
        if accept_json:
            headers["Accept"] = "application/json"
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
            resp = self.opener.open(req)
        except urllib.error.HTTPError as err:
            resp = err
        raw = resp.read()
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw.decode(errors="replace")
        return resp.status, resp.headers, payload

    def follow(self, url, stop, hops=12):
        """GET redirects until stop(url); returns (url, last status, last body)."""
        status, body = None, None
        for _ in range(hops):
            if stop(url):
                return url, status, body
            status, headers, body = self.call("GET", url, accept_json=False)
            loc = headers.get("Location")
            if not loc:
                return url, status, body
            url = urllib.parse.urljoin(url, loc)
        raise SystemExit(f"too many redirects at {url}")


admin = Browser()


def check(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail else ""), flush=True)
    if not ok:
        FAILED.append(label)
    return ok


def note(label, value):
    print(f"NOTE  {label}: {value}", flush=True)


def q(url):
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}


def csrf_of(flow):
    return next((n["attributes"]["value"] for n in flow["ui"]["nodes"]
                 if n["attributes"].get("name") == "csrf_token"), "")


def oidc_nodes(flow):
    return [(n["attributes"].get("name"), n["attributes"].get("value"),
             ((n.get("meta") or {}).get("label") or {}).get("text"))
            for n in flow["ui"]["nodes"] if n["group"] == "oidc"]


def messages(flow):
    return [(m["id"], m["text"]) for m in (flow.get("ui") or {}).get("messages") or []]


def idp_sign_in(b, authorize_url, subject, claims):
    """The mock IdP's interactive form: any subject, any claims. Returns
    where the IdP sends the browser back to (Kratos's callback)."""
    status, _, html = b.call("GET", authorize_url, accept_json=False)
    assert status == 200 and 'name="username"' in html, (status, str(html)[:200])
    status, headers, _ = b.call("POST", authorize_url, {"username": subject, "claims": json.dumps(claims)},
                                form=True, accept_json=False)
    assert status in (302, 303), status
    return headers["Location"]


def kratos_end(b, callback):
    """Follow Kratos's callback until the browser leaves Kratos and Hydra."""
    return b.follow(callback, stop=lambda u: not (u.startswith(KRATOS) or u.startswith(HYDRA)))[0]


def describe_landing(b, landed, kind="login"):
    if "/error?id=" in landed:
        _, _, err = b.call("GET", f"{KRATOS}/self-service/errors?id={q(landed)['id']}")
        note("  the error", json.dumps(err.get("error"))[:400])
    elif "flow=" in landed:
        _, _, f = b.call("GET", f"{KRATOS}/self-service/{kind}/flows?id={q(landed)['flow']}")
        note("  the flow's state and messages", (f.get("state"), messages(f)))


def password_session(b, email, password):
    _, _, flow = b.call("GET", f"{KRATOS}/self-service/login/browser")
    status, _, body = b.call("POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
        "method": "password", "identifier": email, "password": password, "csrf_token": csrf_of(flow)})
    assert status == 200, (status, body)


def identity(identity_id):
    _, _, ident = admin.call("GET", f"{KRATOS_ADMIN}/admin/identities/{identity_id}?include_credential=oidc")
    return ident


def oidc_identifiers(identity_id):
    return ((identity(identity_id).get("credentials") or {}).get("oidc") or {}).get("identifiers") or []


# ── 0. An account as the app makes them: email and password ────────────
status, _, ident = admin.call("POST", f"{KRATOS_ADMIN}/admin/identities", {
    "schema_id": "staff", "traits": {"email": EMAIL_A},
    "credentials": {"password": {"config": {"password": PASSWORD_A}}}})
assert status == 201, (status, ident)
ID_A = ident["id"]

# ── 1. The login form, and an SSO login that isn't linked (§9.3) ───────
b = Browser()
_, _, flow = b.call("GET", f"{KRATOS}/self-service/login/browser")
note("login form's oidc nodes", oidc_nodes(flow))
status, _, body = b.call("POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
    "method": "oidc", "provider": "clinic-a", "csrf_token": csrf_of(flow),
    "upstream_parameters": {"login_hint": EMAIL_A}})
authorize = (body or {}).get("redirect_browser_to", "")
check("an oidc login sends the browser to the institution's IdP",
      authorize.startswith("http://idp:8080/clinic-a/authorize"), f"status {status}")
params = q(authorize)
check("upstream_parameters.login_hint reaches the IdP", params.get("login_hint") == EMAIL_A, params.get("login_hint"))
note("redirect_uri Kratos gives the IdP", params.get("redirect_uri"))
note("scope, PKCE", (params.get("scope"), params.get("code_challenge_method")))
landed = kratos_end(b, idp_sign_in(b, authorize, SUBJECT_A, {"email": EMAIL_A}))
note("an unlinked SSO login ends at", landed)
describe_landing(b, landed)
_, _, found = admin.call("GET", f"{KRATOS_ADMIN}/admin/identities?credentials_identifier={urllib.parse.quote(EMAIL_A)}")
check("no identity was registered for the unlinked subject", len(found) == 1, len(found))
check("the account didn't get the subject", oidc_identifiers(ID_A) == [], oidc_identifiers(ID_A))
check("and no session", b.call("GET", f"{KRATOS}/sessions/whoami")[0] == 401)

# ── 2. Linking from settings (D17) ────────────────────────────────────
b2 = Browser()
password_session(b2, EMAIL_A, PASSWORD_A)
_, _, sflow = b2.call("GET", f"{KRATOS}/self-service/settings/browser")
note("settings form's oidc nodes", oidc_nodes(sflow))
status, _, body = b2.call("POST", f"{KRATOS}/self-service/settings?flow={sflow['id']}", {
    "method": "oidc", "link": "clinic-a", "csrf_token": csrf_of(sflow)})
authorize = (body or {}).get("redirect_browser_to", "")
check("linking sends the browser to the IdP", authorize.startswith("http://idp:8080/clinic-a/authorize"),
      f"status {status}: {str(body)[:200]}")
if authorize:
    landed = kratos_end(b2, idp_sign_in(b2, authorize, SUBJECT_A, {"email": "someone.else@institution.example"}))
    note("linking ends at", landed)
    describe_landing(b2, landed, "settings")
check("the identity now holds the subject", oidc_identifiers(ID_A) == [f"clinic-a:{SUBJECT_A}"], oidc_identifiers(ID_A))
check("linking leaves the traits alone (the IdP's email differs)", identity(ID_A)["traits"] == {"email": EMAIL_A},
      identity(ID_A)["traits"])

# ── 3. SSO sign-in through Hydra, and its amr (§9.3 enforcement) ───────
REDIRECT = f"{APP}/api/auth/callback"
admin.call("DELETE", f"{HYDRA_ADMIN}/admin/clients/spike-web")
_, _, client = admin.call("POST", f"{HYDRA_ADMIN}/admin/clients", {
    "client_id": "spike-web", "grant_types": ["authorization_code"], "response_types": ["code"],
    "scope": "openid", "redirect_uris": [REDIRECT], "token_endpoint_auth_method": "client_secret_basic",
    "skip_consent": True, "skip_logout_consent": True})
SECRET = client["client_secret"]


def hydra_sign_in(b, submit):
    """/oauth2/auth → the login page → `submit(b, flow)` → consent → code →
    ID token. Returns (consent request, ID token claims)."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = f"{HYDRA}/oauth2/auth?" + urllib.parse.urlencode({
        "client_id": "spike-web", "response_type": "code", "scope": "openid", "redirect_uri": REDIRECT,
        "state": secrets.token_urlsafe(12), "nonce": secrets.token_urlsafe(12),
        "code_challenge": challenge, "code_challenge_method": "S256"})
    url = b.follow(url, stop=lambda u: u.startswith(APP))[0]
    login_challenge = q(url)["login_challenge"]
    _, headers, _ = b.call("GET", f"{KRATOS}/self-service/login/browser?login_challenge={login_challenge}",
                           accept_json=False)
    _, _, flow = b.call("GET", f"{KRATOS}/self-service/login/flows?id={q(headers['Location'])['flow']}")
    url = b.follow(submit(b, flow), stop=lambda u: u.startswith(APP))[0]
    assert url.startswith(f"{APP}/api/auth/consent"), url
    cq = urllib.parse.urlencode({"consent_challenge": q(url)["consent_challenge"]})
    _, _, creq = admin.call("GET", f"{HYDRA_ADMIN}/admin/oauth2/auth/requests/consent?{cq}")
    _, _, accepted = admin.call("PUT", f"{HYDRA_ADMIN}/admin/oauth2/auth/requests/consent/accept?{cq}", {
        "grant_scope": creq["requested_scope"]})
    url = b.follow(accepted["redirect_to"], stop=lambda u: u.startswith(APP))[0]
    basic = base64.b64encode(f"spike-web:{SECRET}".encode()).decode()
    _, _, tokens = admin.call("POST", f"{HYDRA}/oauth2/token", {
        "grant_type": "authorization_code", "code": q(url)["code"], "redirect_uri": REDIRECT,
        "code_verifier": verifier}, form=True, headers={"Authorization": f"Basic {basic}"})
    claims = json.loads(base64.urlsafe_b64decode(tokens["id_token"].split(".")[1] + "=="))
    return creq, claims


def by_sso(subject, email):
    def submit(b, flow):
        _, _, body = b.call("POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
            "method": "oidc", "provider": "clinic-a", "csrf_token": csrf_of(flow)})
        return kratos_end(b, idp_sign_in(b, body["redirect_browser_to"], subject, {"email": email}))
    return submit


def by_password(email, password):
    def submit(b, flow):
        _, _, body = b.call("POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
            "method": "password", "identifier": email, "password": password, "csrf_token": csrf_of(flow)})
        return body["redirect_browser_to"]
    return submit


creq, claims = hydra_sign_in(Browser(), by_sso(SUBJECT_A, EMAIL_A))
check("an SSO sign-in reaches the app as the linked account", claims["sub"] == ID_A, claims["sub"])
note("SSO: consent request amr/acr", (creq.get("amr"), creq.get("acr")))
note("SSO: ID token amr/acr", (claims.get("amr"), claims.get("acr")))
check("the ID token's amr says oidc", "oidc" in (claims.get("amr") or []), claims.get("amr"))
_, pclaims = hydra_sign_in(Browser(), by_password(EMAIL_A, PASSWORD_A))
note("password: ID token amr/acr", (pclaims.get("amr"), pclaims.get("acr")))
check("a password sign-in's amr doesn't say oidc", "oidc" not in (pclaims.get("amr") or []), pclaims.get("amr"))

# ── 4. An admin pre-setting the subject (D17's alternative) ───────────
EMAIL_B = f"b+{RUN}@clinic.example"
status, _, ident_b = admin.call("POST", f"{KRATOS_ADMIN}/admin/identities", {
    "schema_id": "staff", "traits": {"email": EMAIL_B},
    "credentials": {"oidc": {"config": {"providers": [{"provider": "clinic-a", "subject": SUBJECT_B}]}}}})
check("the admin API accepts an identity with a preset oidc subject", status == 201,
      f"status {status}: {str(ident_b)[:200]}")
if status == 201:
    _, bclaims = hydra_sign_in(Browser(), by_sso(SUBJECT_B, EMAIL_B))
    check("the preset subject signs in as that identity", bclaims["sub"] == ident_b["id"])

# ── 5. A disabled account's SSO login ─────────────────────────────────
admin.call("PATCH", f"{KRATOS_ADMIN}/admin/identities/{ID_A}",
           [{"op": "replace", "path": "/state", "value": "inactive"}])
b5 = Browser()
_, _, flow = b5.call("GET", f"{KRATOS}/self-service/login/browser")
_, _, body = b5.call("POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
    "method": "oidc", "provider": "clinic-a", "csrf_token": csrf_of(flow)})
landed = kratos_end(b5, idp_sign_in(b5, body["redirect_browser_to"], SUBJECT_A, {"email": EMAIL_A}))
note("a disabled identity's SSO login ends at", landed)
describe_landing(b5, landed)
check("a disabled identity gets no session by SSO", b5.call("GET", f"{KRATOS}/sessions/whoami")[0] == 401)
admin.call("PATCH", f"{KRATOS_ADMIN}/admin/identities/{ID_A}",
           [{"op": "replace", "path": "/state", "value": "active"}])

# ── 6. Unlinking from settings, with the password still there ─────────
_, _, sflow = b2.call("GET", f"{KRATOS}/self-service/settings/browser")
note("settings form's oidc nodes once linked", oidc_nodes(sflow))
status, _, body = b2.call("POST", f"{KRATOS}/self-service/settings?flow={sflow['id']}", {
    "method": "oidc", "unlink": "clinic-a", "csrf_token": csrf_of(sflow)})
note("unlink answered", (status, body.get("state") if isinstance(body, dict) else str(body)[:200]))
check("unlinking removes the subject", oidc_identifiers(ID_A) == [], oidc_identifiers(ID_A))

# ── 7. Adding an institution: does Kratos pick it up without a restart? ─
path = "kratos/kratos.yml"
original = open(path).read()
added = original.replace("            # PROVIDERS-B (the hot-reload check adds a provider here)\n", """          - id: clinic-b
            provider: generic
            label: Clinic B
            client_id: haputele
            client_secret: spike-only-client-secret
            issuer_url: http://idp:8080/clinic-b
            mapper_url: file:///etc/config/kratos/oidc.jsonnet
            scope: [openid, email]
""")
assert added != original
try:
    with open(path, "w") as fh:
        fh.write(added)
    seen = []
    for _ in range(15):
        time.sleep(2)
        _, _, flow = Browser().call("GET", f"{KRATOS}/self-service/login/browser")
        seen = [v for _, v, _ in oidc_nodes(flow)]
        if "clinic-b" in seen:
            break
    note("providers offered after adding clinic-b to kratos.yml (up to 30s)", seen)
finally:
    with open(path, "w") as fh:
        fh.write(original)

print("\nFAILED: " + ", ".join(FAILED) if FAILED else "\nALL CHECKS PASSED")
