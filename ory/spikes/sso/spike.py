"""SSO-1 spike: what Kratos OSS v26.2.0's OIDC method does for HapuTele (plan §9).

Runs inside compose.yml's network (see there). Plays the browser, the app's
login and settings pages and its consent handler; the mock IdP signs in
whatever subject it's given. Prints PASS/FAIL for what the plan assumes and
NOTE for what it doesn't say. Standard library only.
"""
import base64
import os
import hashlib
import http.cookiejar
import json
import secrets
import sys
import time
import traceback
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


def section(title):
    """Run a section; an exception fails it without stopping the others."""
    def run(fn):
        print(f"\n## {title}", flush=True)
        try:
            fn()
        except Exception:
            traceback.print_exc()
            FAILED.append(f"{title} (crashed)")
        return fn
    return run


def identity_count():
    _, _, found = admin.call("GET", f"{KRATOS_ADMIN}/admin/identities?page_size=500")
    return len(found)


def by_identifier(identifier):
    _, _, found = admin.call(
        "GET", f"{KRATOS_ADMIN}/admin/identities?credentials_identifier={urllib.parse.quote(identifier)}")
    return found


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


@section("1. The login form, and an SSO login that isn't linked (§9.3)")
def _():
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
    before = identity_count()
    # An email claim nobody has: a registration would succeed with it.
    landed = kratos_end(b, idp_sign_in(b, authorize, SUBJECT_A, {"email": f"stranger+{RUN}@institution.example"}))
    note("an unlinked SSO login ends at", landed)
    check("it returns to the login page with a new flow", landed.startswith(f"{APP}/login?flow="), landed)
    _, _, f = b.call("GET", f"{KRATOS}/self-service/login/flows?id={q(landed).get('flow')}")
    check("with message 4000001 (registration disabled)", [m for m, _ in messages(f)] == [4000001], messages(f))
    check("no identity was created", identity_count() == before, (before, identity_count()))
    check("nobody holds the subject", by_identifier(f"clinic-a:{SUBJECT_A}") == [])
    check("and there's no session", b.call("GET", f"{KRATOS}/sessions/whoami")[0] == 401)


@section("2. Linking from settings (D17)")
def _():
    b2 = Browser()
    password_session(b2, EMAIL_A, PASSWORD_A)
    _, _, sflow = b2.call("GET", f"{KRATOS}/self-service/settings/browser")
    note("settings form's oidc nodes", oidc_nodes(sflow))
    status, _, body = b2.call("POST", f"{KRATOS}/self-service/settings?flow={sflow['id']}", {
        "method": "oidc", "link": "clinic-a", "csrf_token": csrf_of(sflow)})
    authorize = (body or {}).get("redirect_browser_to", "")
    check("linking sends the browser to the IdP", authorize.startswith("http://idp:8080/clinic-a/authorize"),
          f"status {status}")
    landed = kratos_end(b2, idp_sign_in(b2, authorize, SUBJECT_A, {"email": "someone.else@institution.example"}))
    _, _, f = b2.call("GET", f"{KRATOS}/self-service/settings/flows?id={q(landed).get('flow')}")
    check("it returns to /settings with state success",
          landed.startswith(f"{APP}/settings?flow=") and f.get("state") == "success", (landed, f.get("state")))
    check("the identity now holds the subject", oidc_identifiers(ID_A) == [f"clinic-a:{SUBJECT_A}"],
          oidc_identifiers(ID_A))
    check("linking leaves the traits alone (the IdP's email differs)", identity(ID_A)["traits"] == {"email": EMAIL_A},
          identity(ID_A)["traits"])


# ── Hydra, as the app uses it ─────────────────────────────────────────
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


def by_sso(subject, email, provider="clinic-a"):
    def submit(b, flow):
        _, _, body = b.call("POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
            "method": "oidc", "provider": provider, "csrf_token": csrf_of(flow)})
        return kratos_end(b, idp_sign_in(b, body["redirect_browser_to"], subject, {"email": email}))
    return submit


def by_password(email, password):
    def submit(b, flow):
        _, _, body = b.call("POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
            "method": "password", "identifier": email, "password": password, "csrf_token": csrf_of(flow)})
        return body["redirect_browser_to"]
    return submit


@section("3. SSO sign-in through Hydra, and its amr (§9.3 enforcement)")
def _():
    creq, claims = hydra_sign_in(Browser(), by_sso(SUBJECT_A, EMAIL_A))
    check("an SSO sign-in reaches the app as the linked account", claims["sub"] == ID_A, claims["sub"])
    check("the consent request's amr is exactly [oidc]", creq.get("amr") == ["oidc"], creq.get("amr"))
    check("so is the ID token's", claims.get("amr") == ["oidc"], claims.get("amr"))
    check("there's no acr", not claims.get("acr") and not creq.get("acr"), (creq.get("acr"), claims.get("acr")))
    # So the app can't tell which institution signed in from Hydra: the
    # callback has to go by the identity's links (§9.3).
    named = {k: creq.get(k) for k in ("context", "acr")} | {k: v for k, v in claims.items() if "provider" in k}
    check("neither the consent request nor the ID token names the provider",
          not any(named.values()), named)
    _, pclaims = hydra_sign_in(Browser(), by_password(EMAIL_A, PASSWORD_A))
    check("a password sign-in's amr is exactly [password]", pclaims.get("amr") == ["password"], pclaims.get("amr"))


@section("4. An admin pre-setting the subject (D17's alternative)")
def _():
    email_b = f"b+{RUN}@clinic.example"
    status, _, ident_b = admin.call("POST", f"{KRATOS_ADMIN}/admin/identities", {
        "schema_id": "staff", "traits": {"email": email_b},
        "credentials": {"oidc": {"config": {"providers": [{"provider": "clinic-a", "subject": SUBJECT_B}]}}}})
    check("the admin API accepts an identity with a preset oidc subject", status == 201,
          f"status {status}: {str(ident_b)[:200]}")
    _, bclaims = hydra_sign_in(Browser(), by_sso(SUBJECT_B, email_b))
    check("the preset subject signs in as that identity", bclaims["sub"] == ident_b["id"])


@section("5. A disabled account's SSO login")
def _():
    admin.call("PATCH", f"{KRATOS_ADMIN}/admin/identities/{ID_A}",
               [{"op": "replace", "path": "/state", "value": "inactive"}])
    try:
        b5 = Browser()
        _, _, flow = b5.call("GET", f"{KRATOS}/self-service/login/browser")
        _, _, body = b5.call("POST", f"{KRATOS}/self-service/login?flow={flow['id']}", {
            "method": "oidc", "provider": "clinic-a", "csrf_token": csrf_of(flow)})
        landed = kratos_end(b5, idp_sign_in(b5, body["redirect_browser_to"], SUBJECT_A, {"email": EMAIL_A}))
        check("it ends on the error page", landed.startswith(f"{APP}/error?id="), landed)
        _, _, err = b5.call("GET", f"{KRATOS}/self-service/errors?id={q(landed).get('id')}")
        error = (err or {}).get("error") or {}
        check("with 401 identity is disabled", (error.get("code"), error.get("message")) == (401, "identity is disabled"),
              error)
        check("and no session", b5.call("GET", f"{KRATOS}/sessions/whoami")[0] == 401)
    finally:
        admin.call("PATCH", f"{KRATOS_ADMIN}/admin/identities/{ID_A}",
                   [{"op": "replace", "path": "/state", "value": "active"}])


@section("6. Unlinking from settings, with the password still there")
def _():
    b6 = Browser()  # a fresh, privileged session
    password_session(b6, EMAIL_A, PASSWORD_A)
    _, _, sflow = b6.call("GET", f"{KRATOS}/self-service/settings/browser")
    check("the settings form offers unlink once linked", ("unlink", "clinic-a", "Unlink Clinic A") in oidc_nodes(sflow),
          oidc_nodes(sflow))
    status, _, body = b6.call("POST", f"{KRATOS}/self-service/settings?flow={sflow['id']}", {
        "method": "oidc", "unlink": "clinic-a", "csrf_token": csrf_of(sflow)})
    check("unlink succeeds", status == 200 and body.get("state") == "success", status)
    check("unlinking removes the subject", oidc_identifiers(ID_A) == [], oidc_identifiers(ID_A))


@section("7. Adding an institution the way the playbook writes config")
def _():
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

    def replace_with(text):
        # A new file renamed over the old one, as Ansible's template does.
        with open(path + ".new", "w") as fh:
            fh.write(text)
        os.replace(path + ".new", path)

    try:
        replace_with(added)
        seen = []
        for _ in range(15):
            time.sleep(2)
            _, _, flow = Browser().call("GET", f"{KRATOS}/self-service/login/browser")
            seen = [v for _, v, _ in oidc_nodes(flow)]
            if "clinic-b" in seen:
                break
        check("a provider added by renaming a new kratos.yml into place is offered without a restart",
              "clinic-b" in seen, seen)
    finally:
        replace_with(original)


print("\nFAILED: " + "; ".join(FAILED) if FAILED else "\nALL CHECKS PASSED")
sys.exit(1 if FAILED else 0)
