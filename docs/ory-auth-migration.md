# Moving HapuTele auth to Ory Kratos and Hydra

**Status:** proposed design, revised after an independent code review and a security review (2026-11-25), and again after a review of this plan and of the Phase 0 spikes (2026-12-08). That review moved recovery wholly into Kratos and replaced admin-set passwords with setup codes (D28). First-run setup followed on 2026-12-09: the setup token now only names the sys-admin, who signs in through Kratos (§3.8, D29). Phase 1 (revocable sessions, no Ory) shipped in #213. The dev Ory stack (`ory/`, the `ory` profile of `docker-compose.yml`) runs and passes `ory/smoke.py`. No app code uses Ory yet.

**Evidence labels**
- **[code]**: checked in this repo.
- **[src]**: checked in Ory source or its OpenAPI spec at tag `v26.2.0`.
- **[docs]**: checked in official docs; URL given.
- **[verified-live]**: confirmed on the dev stack, by `ory/smoke.py`, the security review (Appendix A) or the Phase 0 spikes (Appendix C). Two Phase 0 checks were done by hand and have no script: the Next.js rewrite (§2.7) and the renderer's node kinds (§3.6). Phase 2 checks them again.
- **[inferred]**: reasoning or estimate, not verified. Phase 0 settled the ones that shaped the design; the rest get checked during implementation.

---

## 1. Summary

**Goal:** stop maintaining our own credential, recovery and session-revocation code, and make room for institutional SSO.

**Architecture:** self-hosted Kratos v26.2.0 and Hydra v26.2.0.
- **Kratos** owns identities, passwords, the password policy, and the login, recovery and settings flows. It is also where institutional SSO plugs in, and it acts as Hydra's login provider.
  - **The backend never handles anyone's password** (D28). Admins, the setup wizard and doctor onboarding give people a one-time **setup code** instead, which they redeem on Kratos's recovery page before choosing a password in Kratos.
  - **First-run setup only names the sys-admin** (§3.8). The sys-admin then signs in through Kratos like everyone else; the app never mints a session outside the OIDC callback.
- **Hydra** is the OIDC provider.
- **FastAPI** becomes a confidential OIDC client of Hydra (a backend-for-frontend, BFF). It runs the authorization-code flow with PKCE and validates the ID token once, in the callback. It then maps the token's `sub` to an account and mints the **existing** app JWT and CSRF cookies.

**What stays the same:**
- `require_role` and every role check;
- the double-submit CSRF pattern and the frontend API clients;
- `username` as the key of `accounts` and of every foreign key that references it.

**What's new for users:**
- Staff sign in with their **email**. Every account must have one, but it is **never verified**, because many rural staff have no working mailbox.
- Admins no longer set passwords: they issue a setup code, handed over in person or emailed. Anyone with a working mailbox can reset their own password by email.
- Disabling an account or changing a password ends that user's sessions immediately.
- **Hard cutover:** no accounts, passwords or sessions carry over. Everyone gets a new account (§7).

**Effort:** core **27–39 person-days**; OIDC SSO **+5–8** (§9).

**Preconditions:**
- **Fix production secrets delivery and backups first** (§8.3, issue #121). Adding a secret today replaces the VM, and the database lives on that VM's disk with no backups.
- **Rate-limit login and recovery at Caddy before cutover** (§3.7). Self-hosted Kratos has no rate limiting, and its 6-digit recovery codes can be brute-forced in about 2 hours [verified-live].
- **Run free OSS Ory only** (D1, decided). From 2027 OSS ships twice a year, and security fixes wait for the next release ([docs](https://www.ory.com/docs/oss/commitment)). §8.5 lists what we do instead.

---

## 2. Architecture

### 2.1 Who does what

- **Kratos:** identities (`traits.email`), bcrypt password hashes and the password policy, self-service login, recovery and settings flows, the recovery-code courier, and later inbound SSO through its OIDC method.
- **Hydra:** an OAuth2/OIDC provider with no user store. It sends login to Kratos through `urls.login` and a `login_challenge` ([docs](https://www.ory.com/docs/hydra/concepts/login)).
  - **It doesn't federate inbound.** Institutional IdPs connect to Kratos. Hydra only sees the result: Kratos accepts Hydra's login request with `subject` set to the identity ID and `amr` set to the Kratos methods [src `hydra/hydra.go`].
- **The app:** roles, the account roster, doctor profiles and approval, ownership checks, transactional mail through Resend, the first-run setup wizard, and its own session cookie.
  - **Roles never become Kratos traits,** and Kratos makes no authorization decisions.
- **Out of scope, but possible later:** partner OAuth2 clients (opaque tokens plus introspection), machine-to-machine `client_credentials`, and "Sign in with HapuTele". Keto isn't adopted.

### 2.2 Login flow (dev URLs)

| Step | What happens | Evidence |
|---|---|---|
| 1 | `/login` without a challenge navigates to `/api/auth/login?next=…`. FastAPI creates `state`, `nonce` and a PKCE verifier, stores them in a signed, per-`state` `oidc_tx_<state prefix>` cookie (so two tabs can log in at once), and 302s to `http://localhost:4444/oauth2/auth` (`response_type=code`, `scope=openid`, S256). | [verified-live, #221] |
| 2 | Hydra 302s to `http://localhost:3000/login?login_challenge=…`. The page opens Kratos `/self-service/login/browser?login_challenge=…`, which returns a flow carrying `oauth2_login_challenge`. | [verified-live] |
| 3 | The user submits email and password, or picks an institution. A fetch-based submit gets a 422 whose `redirect_browser_to` points at Hydra, and the page navigates there. | [verified-live] |
| 4 | Hydra 302s to `urls.consent`. It does this **even with `skip_consent: true`**: the request arrives with `skip=false` and `client.skip_consent=true`. | [verified-live] |
| 5 | The consent handler reads `GET /admin/oauth2/auth/requests/consent`. For the first-party client it calls `PUT …/consent/accept` with `grant_scope=["openid"]` and `session.id_token.preferred_username`, then 302s to `redirect_to`. | [verified-live] |
| 6 | Hydra 303s to `/api/auth/callback?code&state`. FastAPI exchanges the code (`client_secret_basic` plus PKCE) over the compose network, then validates the ID token: JWKS signature, `iss`, `aud`, `exp` and `nonce`. | [verified-live]; claims `amr, at_hash, aud, auth_time, exp, iat, iss, jti, nonce, preferred_username, rat, sid, sub` |
| 7 | FastAPI loads the account whose `kratos_identity_id` equals `sub` and runs the post-login checks (disabled; doctor pending, rejected or inactive). It then calls `create_token` and `set_session_cookies` and redirects to `next`. | [code] `security.py:64-77,107-138` |

### 2.3 The app session

- **The cookie holds an app-minted HS256 JWT, not the ID token.**
  - There's no JWKS fetch per request, the role comes from the database, and the `sv` claim works.
  - The ID token's default lifetime is 1h, so carrying it would force refreshes.
  - The raw ID token is kept only in an HttpOnly `oidc_idt` cookie scoped to `Path=/api/auth/`, used as `id_token_hint` at logout.
  - Every app-signed token carries a `typ` claim, and each decoder checks it (since Phase 1). After Phase 2 there are two, `session` and `oidc_tx`: the setup JWT and its `setup` type go (§3.8). They share `JWT_SECRET`.
- **Lifetime:** `exp = min(now + JWT_EXPIRE_MIN, auth_time + Kratos session lifespan)`, which is 8h.
  - **No refresh tokens.** With the client's scope limited to `openid`, Hydra issues none [verified-live].
  - **No `prompt=none` iframe.** When the app JWT expires, the existing 401 → `/login` → `/api/auth/login` path signs the user in again. This is silent while both the Kratos session and Hydra's remembered login are alive [verified-live, #221].
  - **Hydra does remember Kratos-driven logins** (`remember=true` rows in `hydra_oauth2_authentication_session`, linked to the Kratos session) [verified-live, #221; Phase 0 saw the table empty]. With a remembered login, Hydra asks with `skip=true` and Kratos accepts at once. Without one, Kratos still has its session but forces a refresh: a password prompt with the identifier hidden (message 1010003), which `/login` shows as "Welcome back".
    - So a revocation must end Hydra's login sessions as well as Kratos's; `IdentityProvider.revoke_sessions` does both.
    - If Hydra remembers person A in a browser whose Kratos session is gone, the next person B is asked for a password twice: Hydra restarts the login when the subject changes, and Kratos then asks B to confirm [verified-live, #221]. Ending only the Kratos session (Kratos's own logout, or the admin API) leaves Hydra's.
    - A remembered login doesn't outlive its `auth_time` plus the Kratos lifespan: Kratos v26.2.0 accepts Hydra logins with `remember_for` set to its session lifespan (upstream `hydra/hydra.go:94`) [code]. The `auth_time` cap stays as a backstop, for a `KRATOS_SESSION_LIFESPAN_MIN` shorter than Kratos's.
- **Revocation: `accounts.session_version`,** carried as the `sv` claim and checked in `current_user` with one primary-key read.
  - **What bumps it:** admin disable, reset, delete and "sign out everywhere"; doctor reject, deactivate and purge; Kratos webhooks after a settings password change or a recovery.
  - **A token without `sv` is invalid.** Deploying Phase 1 therefore signs everyone out once.
  - **Backstop for a failed webhook** (D26): the password is already saved when Kratos calls the webhook, so a lost call would leave stolen sessions alive. The reconcile job also bumps `sv` when an identity's `credentials.password.updated_at` is newer than the account's `sessions_revoked_at`; the field moves on every recovery and settings change [verified-live, Phase 0]. An admin `PUT` of a password recreates the credential, so its `created_at` moves with it and it reads as never written [verified-live, #222]; the app makes none (D28). Run it every 5 minutes.
  - **Not covered by `sv`:** LiveKit tokens and S3 presigned URLs keep working until they expire. Keep their lifetimes short.
- **Username and role come from the app DB,** looked up by `sub`.
  - Role never goes into the token: it would go stale within a session and leak to any future partner client.
  - `preferred_username` is injected at consent, for logs and display only [verified-live].
- **The primary-key read also stops other app tokens being used as sessions.** An `oidc_tx` token is signed with the same secret, but it has no matching account and no `typ: session`.
- **Only the ID token is validated, once, in the callback.**
  - Use `PyJWKClient` on `http://hydra:4444/.well-known/jwks.json`, refetching when an unknown `kid` appears.
  - Access tokens aren't used. Future partner APIs should use opaque tokens plus introspection.

### 2.4 Logout

1. `POST /auth/logout` requires the CSRF check but **not a valid session**. Otherwise a revoked session would get a 401, the frontend would go to `/login`, and the live Kratos session would sign the user straight back in.
   - It clears the app cookies and returns `{redirectTo}`, a Hydra `/oauth2/sessions/logout?id_token_hint=…&post_logout_redirect_uri=…/login&state=…` URL.
   - `redirectTo` is `null` when the browser has no `oidc_idt` (a session from the setup wizard, or none). The frontend then ends the Kratos session through `POST /auth/kratos/sign-out` (#220), never Kratos's own logout, which isn't public (§8.5).
   - An expired ID token is accepted as the hint [verified-live, #221].
   - A Hydra logout without a hint reaches the handler with `rp_initiated=false`, so the handler rejects it and sends the browser to `/login`, and the Kratos session survives [verified-live, #221; the earlier note that it skips the handler was wrong].
2. Hydra **always** redirects to `urls.logout?logout_challenge=…`, even with `skip_logout_consent: true` on the client [verified-live].
3. The logout-challenge handler accepts only when `rp_initiated` is true and the client is ours.
4. Because `urls.identity_provider.url` is set, Hydra also ends the Kratos session [verified-live].

### 2.5 CSRF

- **The app API keeps double-submit.** The callback mints the `csrf_token` cookie.
  - There's no name clash: Kratos's cookie is `csrf_token_<hash>`, while `readCookie` matches the exact prefix `csrf_token=` (`frontend/src/lib/api.ts:57-60`).
  - **Origin and Sec-Fetch-Site** (#221, `deps.py`): on an unsafe request, a present `Origin` decides. It passes if it is the app's (from `FRONTEND_BASE_URL` or `OIDC_REDIRECT_URI`) or in `CORS_ALLOW_ORIGINS`, whatever `Sec-Fetch-Site` says, and anything else gets 403 `csrf_failed`. Without an `Origin`, `Sec-Fetch-Site: cross-site` is refused; `same-site` passes, since dev serves the frontend and API on different ports.
  - D19 keeps Kratos and Hydra on the app's origin, so no sibling host can set the CSRF cookie. If they ever move to an `auth.` subdomain, bind the token to the session with an HMAC.
- **The OIDC leg** is protected by `state`, PKCE and `nonce`.
- **Kratos and Hydra protect their own flows.** Kratos uses its anti-CSRF cookie plus the `csrf_token` UI node, which our screens must submit. The token is per cookie, not per flow: one taken from a login flow is accepted on a recovery flow [verified-live, Phase 0].
  - **Caddy also refuses cross-site writes** to the Ory paths: a POST with `Sec-Fetch-Site` other than `same-origin` or `none`, or a foreign `Origin`, gets a 404 [verified-live, Phase 0].
- **The consent and logout handlers** auto-accept only for the first-party client, and logout only when it's RP-initiated.

### 2.6 The OAuth2 client `haputele-web`

- **Settings:** `grant_types=[authorization_code]`, `response_types=[code]`, `scope=openid`, `token_endpoint_auth_method=client_secret_basic`, `skip_consent`, `skip_logout_consent`.
- **A static `client_id` is honoured** [verified-live].
- **Redirect URIs:**
  - dev: `http://localhost:3000/api/auth/callback`, plus `http://localhost:8000/auth/callback` for backend-only contract tests;
  - prod: `https://<domain>/api/auth/callback` only (never the `localhost` URIs);
  - post-logout: `…/login`.
- **Bootstrap:** `hydra import oauth2-client` isn't idempotent, so add `app/scripts/ensure_oidc_client.py`, run by a one-shot `hydra-client` compose job once `hydra` is healthy, like the migrate jobs.
  - It GETs `/admin/clients/haputele-web`, POSTs if the client is missing, and PUTs if it differs.
  - The client secret comes from env.
  - **Not from `api`'s entrypoint, and `api` doesn't depend on Hydra.** The entrypoint runs under `set -e`, so a step there that waits for Hydra would keep the whole app down whenever Hydra is, even for users with a valid session. `api` starts on its own. Only `/auth/login`, the callback and the consent and logout handlers need Hydra. They are browser navigations, so while it's down they redirect to `/login?error=identity_unavailable` rather than answer 503; `POST /auth/logout` needs no Hydra at all.
  - Hydra never returns a client's secret, so the job checks it at the token endpoint: with a made-up code, the right secret gets `invalid_grant` and a wrong one `invalid_client`, and only the latter makes it PUT the client.
  - `OIDC_EXTRA_REDIRECT_URIS` adds the dev-only `http://localhost:8000/auth/callback`; leave it empty in prod.
- **For SSO:** every login, password or SSO, reaches the app as the same kind of ID token. Its `amr` claim (`password` or `oidc`) lets the callback enforce "SSO required for institution X" (§9.3).

### 2.7 Routing and cookies

- **Dev (as built):** the frontend calls Kratos's public API at `http://localhost:4433` cross-origin, with CORS for `http://localhost:3000` and credentials. Hydra is at `http://localhost:4444`. All ports bind to loopback.
- **The internal listener** (#222): `python -m app.serve` runs `app.main:app` on 8000 and `app.internal:app` on 8001 in one process. The internal app serves only `/internal/kratos/*` and `/health`, with no OpenAPI; the public app has no `/internal` routes at all. Neither compose file publishes 8001, and the Caddyfile only proxies `api:8000`, so Caddy can't reach it even by mistake in a path rule.
- **Prod:** serve both public APIs on the app's origin, ahead of `handle_path /api/*` in the Caddyfile:
  ```
  handle_path /.ory/kratos/public/* { reverse_proxy kratos:4433 }
  handle_path /.ory/hydra/*         { reverse_proxy hydra:4444 }
  ```
  - Set Kratos `serve.public.base_url` and Hydra `urls.self.issuer` to the matching sub-paths.
  - **Sub-paths work** [verified-live, Phase 0]: with `SERVE_PUBLIC_BASE_URL` and Hydra's `URLS_SELF_ISSUER`/`URLS_SELF_PUBLIC` set to the sub-paths, the whole smoke test passes through Caddy. The discovery document, the ID token's `iss` and Kratos's form actions all carry the sub-path, and Kratos's cookies are `Path=/`. No `auth.` subdomain needed (D19).
  - In prod these become path allowlists rather than whole-prefix proxies (§8.5). `ory/spikes/subpath/` reproduces both.
  - Discovery and JWKS aren't public, so `api` takes the issuer from `OIDC_ISSUER` and fetches JWKS and tokens over `HYDRA_PUBLIC_INTERNAL_URL`.
- **Dev, later:** add Next.js rewrites for `/.ory/kratos/public/:path*` and `/.ory/hydra/:path*`, so dev matches prod. The dev rewrite passes 3xx statuses, an external `Location` and several `Set-Cookie` headers through unchanged, including `Path=/api/auth/` cookies [verified-live, Phase 0, `next dev`].
- **Never expose the admin ports** (4434 and 4445). They are unauthenticated: the Kratos admin API can create identities and issue recovery codes, and the Hydra admin API can accept a login for any subject.
  - In prod, publish no admin ports at all ([production checklist](https://www.ory.com/docs/kratos/guides/production)).
  - **A separate network isn't enough by itself.** Compose networks attach to containers, not to listeners: Kratos and Hydra must share a network with Caddy for their public ports, and an admin listener on `0.0.0.0` answers there too. Kratos and Hydra also call each other's admin APIs (`oauth2_provider.url`, `urls.identity_provider.url`), so both need the internal network, not only `api`.
  - **So:** put `api`, `kratos` and `hydra` on an internal `ory_admin` network with fixed addresses, and bind each admin listener to its container's `ory_admin` address (`serve.admin.host`). `api` and the cross-calls use aliases that exist only on that network (`kratos-admin:4434`, `hydra-admin:4445`). Caddy, the frontend and LiveKit never join `ory_admin`.
  - **Verified** [verified-live, Phase 0]: from Caddy's container, neither admin API answers by service name, alias or address, while Kratos and Hydra reach each other through the aliases and the whole smoke test passes. Health checks move to the public port, since the admin listener no longer answers on `127.0.0.1`. `ory/spikes/admin-network/` reproduces it.
  - **So only `api` can ask Kratos for anything an admin does.** An admin in the app calls the backend, which checks their role and the target account's (#215), builds the Kratos request itself, and never forwards a request or a Kratos identity ID from the browser.
  - Dev publishes them on loopback, for the smoke test.
- **The Kratos webhook never goes through Caddy.** `api` serves `/internal/kratos/events` on a second, internal-only listener (port 8001), which Caddy doesn't proxy. A denylist rule in front of `/api/*` would be fragile.
- **Cookies are host-only** (`COOKIE_DOMAIN` empty, `variables.tf:69`), `SameSite=Lax`, `path=/`.

---

## 3. Identities and accounts

### 3.1 Identity schema

This is `ory/kratos/identity.schema.json` [verified-live]:

```json
{
  "$id": "https://haputele.local/schemas/staff.v1.json",
  "$schema": "http://json-schema.org/draft-07/schema#",
  "title": "HapuTele staff account",
  "type": "object",
  "properties": {
    "traits": {
      "type": "object",
      "properties": {
        "email": {
          "type": "string", "title": "Email", "format": "email",
          "minLength": 3, "maxLength": 320,
          "ory.sh/kratos": {
            "credentials": { "password": { "identifier": true } },
            "recovery": { "via": "email" }
          }
        }
      },
      "required": ["email"],
      "additionalProperties": false
    }
  }
}
```

- **Email is the only login identifier, and it is required.** Kratos stores it lowercased, so login and uniqueness are case-insensitive [verified-live].
- **No verification.** The schema has no `verification` key and `selfservice.flows.verification.enabled` is `false`. Identities carry no verifiable addresses, and login doesn't depend on them [verified-live].
- **No `username` trait.** The app maps `sub` to its own `username`.
- **Users can't edit traits.** Registration and the `profile` method are disabled, so the settings flow changes only the password (and later SSO links). Only the admin API writes traits, and only the backend calls it.
- **Role is never a trait.** It stays in `accounts.role`.
- **Set `external_id = username` when creating an identity.** It is unique and fetchable through `GET /admin/identities/by/external/{externalID}`, which helps reconciliation.

### 3.2 Email and username

- **Every account must have an email, but not a working mailbox.** Today only doctors have one: `doctor.email` is NOT NULL, while `accounts` has no email column and admin and health worker accounts carry only a free-text `contact` [code].
  - **`accounts.email`** is a lowercased `String(320)` with a partial unique index `WHERE email IS NOT NULL`. It is the login email and mirrors the Kratos trait for listing, search and Resend.
  - **`doctor.email` is `String(255)`** (`models.py:64`). `0020` widens it to 320, so one `NewEmail` rule fits both columns.
  - **It stays nullable.** A rejected doctor's account row is a tombstone: reject sets its `email` and `kratos_identity_id` to NULL, and `doctor.email` keeps the audit copy. Rejected doctors keep their email on purpose: the partial index `doctor_one_live_email_idx` (`0014_doctor_status_audit.py:27-31`) lets a reapply reuse the address [code]. The identity service makes the email required for every live account.
  - **`doctor.email` stays** as the doctor's profile and audit copy (D22). The identity service writes it together with `accounts.email` while the doctor is live, so its current readers (`doctors.py`, `doctor_invites.py`, the onboarding peek) keep working.
  - **Every write goes through the identity service:** `create_doctor`, `consume_new_doctor`, `update_doctor`, account create and update, and setup. It writes Kratos first, then the app.
  - **Email is a required field** wherever an account is created: the account forms (the sys-admin creates admins, admins create health workers, per `PERMITTED_TARGETS`, `accounts.py:57-62`), the setup wizard, legacy doctor create and onboarding.
- **Staff with no mailbox get a placeholder address at `haputele.local`**, such as `nimal.hw@haputele.local` (D24, decided).
  - `.local` is reserved for local-network names (RFC 6762), so nobody can own the domain publicly and mail to it can't be delivered.
  - **Nothing sends mail there:**
    - placeholder accounts get their setup codes in person, never by email;
    - Kratos's recovery mail for them is dropped by the app's mail delivery (§3.5);
    - `send_email` treats the domain as suppressed.
  - **Validation:**
    - Kratos accepts it [verified-live].
    - The app's `EmailStr` (`pydantic` 2.14.4 with `email-validator` 2.4.0) rejects any `.local` address as a special-use name, as it does `.invalid` [verified-live].
    - `NewEmail` therefore accepts exactly `@<PLACEHOLDER_EMAIL_DOMAIN>` through a targeted rule, and sends every other address through `EmailStr` unchanged.
    - Don't remove `local` from email-validator's global special-use list: that would also admit addresses like `x@printer.local` [verified-live].
    - The frontend's zod `.email()` and `type="email"` should accept it [inferred].
- **`username` stays the app's internal key.**
  - The app never sees what the user typed at login; the callback maps `sub` to `accounts.kratos_identity_id`.
  - The 7 foreign keys (§7.3) and the ownership checks are unaffected.
  - Emails change, for example when people move institution or fix a typo; keys shouldn't.
- **New accounts don't choose a username (D23).**
  - The app derives an immutable one from the email: the lowercased local part, reduced to `[a-z0-9._-]`, with `-2`, `-3`… on collision. Usernames appear in URL paths such as `/accounts/{username}`.
  - A reserved list (`admin`, `sys-admin`, `root`, `system`, `support`…) is never derived.
  - It is used in audit trails and LiveKit identities (`hw-{username}`).
- **Changing an account's email changes its login.** Admins must tell the user.

**Risk of unverified emails.** Recovery goes to whoever owns the address.
- If an admin mistypes an address, or invents one on a public provider, the real owner of that address can reset the password and take over the account.
- **Emailed setup codes are the sharper edge:** a mistyped address hands a stranger a code for an account that already has its role.
- **Mitigations:**
  - placeholder addresses only at `haputele.local`, which can't receive mail (D24);
  - the account form asks the admin to confirm the address and warns when it's on a public provider;
  - setup codes expire after 24h, and those for admin accounts are handed over in person, never emailed (D25);
  - recovery limited at Caddy (§3.7).
- **Doctors are lower risk:** their address is the one their onboarding invite reached.

### 3.3 Account lifecycle

| Action | Design |
|---|---|
| **Setup codes** (every path where someone gets access) | A Kratos admin recovery code for the identity (`POST /admin/recovery/code`, 24h), with its `/recovery?flow=…` link. The app shows it to the admin once, to hand over in person, or emails it through Resend; admin accounts' codes are never emailed (D25). The user enters the code on Kratos's recovery page and chooses a password in the settings flow, under Kratos's password policy [verified-live, Phase 0]. The backend never sees the password (D28). Kratos can't revoke a code it has issued, and an earlier code still redeems after a later one has been used [verified-live, #220]. So every new code for an existing identity replaces the identity (next row), which ends the earlier codes with it. |
| **Create an operating account** | The admin enters an email and a role. The app creates a password-less identity and issues a setup code. The account shows "awaiting setup" until a password is set. |
| **Reset a password** | `sv++` and commit; end the identity's Kratos and Hydra sessions; delete it; create a new password-less identity with the same email, inactive if the account is disabled or its doctor deactivated; then issue a setup code. Deleting the identity takes its password and every earlier setup code with it; Kratos frees the email at once [verified-live, #220]. Phase 0 overwrote the password with random bytes instead, which left earlier codes working for up to 24h. The backend never writes a credential. A doctor's "new setup code" (a reissue) replaces the identity the same way. Who may reset whom is unchanged: admins reset health workers; only the sys-admin resets admins (#215 makes this a permission). |
| **Self-service password change** | Kratos settings flow, with `privileged_session_max_age: 5m` because clinic computers are shared. `revoke_active_sessions` signs out other devices, and a webhook bumps `sv`. The sys-admin's own password change moves here too; `_self_editable_account`'s password path is removed at cutover. |
| **Self-service recovery** | Kratos recovery, started publicly on Kratos's recovery page: a 6-digit code by email, valid 15 minutes. Unknown addresses get the same response and no mail [verified-live]. Caddy limits it per IP and across all IPs (§3.7). After recovery, the `revoke_active_sessions` hook and a webhook (`sv++`) run. |
| **Disable / enable** | Stamp `disabled_at` and bump `sv`, then set the identity `inactive`, which revokes its Kratos sessions ([docs](https://www.ory.com/docs/identities/model/activate-deactivate-user-login-state)). Enable sets it `active`; the user signs in again. |
| **Delete an operating account** | Check references, delete the app row, then delete the identity. |
| **Legacy doctor create** | As for operating accounts: a password-less identity and a setup code. The username is derived; `DoctorCreate.username` and the password field go. Auto-approved, as today. |
| **New-doctor invite by email** | Unchanged: the invite token, the `/doctor-onboarding/{token}` page and the "invited" queue stay. |
| **New-doctor onboarding submit** | The app validates, stores files in S3, creates a password-less identity with the doctor's email, then creates the `accounts` and `Doctor` rows with `approved_at = NULL`. It returns a setup code to the browser that submitted the form (it holds the emailed invite token), and the page continues into Kratos's recovery page to choose a password; it hands the code over in `sessionStorage`, never the URL, and `/recovery` fills it in. The form no longer asks for a username or a password. |
| **Pending approval** | The identity stays active. The callback refuses to mint a session and redirects to `/login?error=account_pending_approval`, which shows the message (D5). `current_user` needs no doctor-status check: a doctor can't get a session while pending, and every later change of status (reject, deactivate) bumps `sv`. |
| **Approve** | App only. |
| **Reject** | `sv++`, the app tombstone, and `accounts.email` and `kratos_identity_id` set to NULL; then **delete the Kratos identity**, which frees the email for a reapply. |
| **Deactivate a doctor** | App flag and `sv++`, then (D4) identity `inactive`. |
| **Purge a rejected doctor** | Delete the app rows, then the identity if one still exists, revoke sessions, then delete the S3 objects. |
| **Admin changes a doctor's email or password** | Email: update the trait and `accounts.email`; it is now their login. Password: as in "Reset a password". |
| **"Awaiting setup" status** | Doctors: the existing `DoctorInvite` rows. Operating accounts: new `accounts.setup_code_issued_at` and `setup_code_expires_at` columns (Alembic, #220). Both are marked done once the identity's `credentials.password.updated_at` is later than the code's issue (`setup_code_issued_at`, or the invite's `created_at`): by the Kratos webhook's `password_changed`, or by the reconcile job in case the webhook's attempts all failed (§5.1). Not by `recovered`: it fires when the code is redeemed, before the person chooses a password in the settings flow that follows [verified-live, #222]. A credential never written since its identity's creation counts as no password chosen (§5.2(r)), and so does one the app's own email write moved last (`accounts.own_password_write_at`): an admin correcting the address of someone awaiting setup doesn't end it [verified-live, #222]. The payload `{event, identity_id}` is verified (Appendix C). |
| **First-run sys-admin setup** | §3.8. The setup token names the sys-admin, who gets a setup code and signs in through Kratos like everyone else. Setup no longer mints the app cookie (D14), and creating other accounts moves out of the wizard to a getting-started checklist. |

### 3.4 Order of operations and compensation

There's no distributed transaction between Kratos and the app.
- **Actions that revoke access:** commit the app change, including `sv++`, first. A Kratos failure then leaves the user more locked out, never less.
- **Creates:** create the Kratos identity first, and delete it if the DB commit fails.
- **Reconciliation** (`identity_reconcile.py`, every 5 minutes, §5.2(r)) converges any remaining drift.

| Action | Order | If a step fails |
|---|---|---|
| Create operating account | validate → app pre-check → Kratos create → DB commit → setup code → show or email | DB fails → delete the identity. Kratos 409 → 422 `email_taken` |
| Reset password | `sv++`, commit → revoke Kratos sessions (and Hydra's, in case they're ever persisted) → delete the identity → NULL `kratos_identity_id`, commit → create the replacement, commit → setup code | Delete fails → 503, nothing deleted. Create fails → 503, the account holds no identity. Either way the user is already signed out, and the admin's retry finishes it |
| Disable / enable | stamp `disabled_at` + `sv++`, commit → Kratos state | Log; the app still blocks; reconcile |
| Delete account | reference check → DB delete commit → Kratos delete | An orphan identity maps to nothing, so it's rejected; reconcile |
| Change email | Kratos trait update → DB commit (`accounts.email`, and `doctor.email` for doctors) | DB fails → restore the old trait; Kratos 409 → 422 `email_taken` |
| Legacy doctor create | Kratos create → DB commit → setup code → show or email | DB fails → delete the identity |
| Reissue setup link | as Reset password → `DoctorInvite` row → email | as Reset password |
| New-doctor onboarding | token check → S3 → Kratos create → DB commit → setup code to the browser | DB fails → delete the identity |
| Approve | app only | — |
| Reject | `sv++` + tombstone + email and identity ID set to NULL, commit → Kratos delete → revoke | Reconcile |
| Deactivate | `sv++` + flag, commit → Kratos inactive → revoke | Reconcile |
| Purge | DB delete commit → Kratos delete → revoke → S3 | Reconcile and log |
| First-run claim | Kratos create (replacing a leftover) → DB tx → setup code | DB fails → delete the identity; if that fails too, a retried claim replaces it (§3.8) |

### 3.5 Mail

- **Kratos decides what to mail; the app delivers all of it.** The app emails the setup codes it issues, like doctor invites and approval mail, through the Resend API, so they pass the `email_suppressions` gate and land in `notification_log`.
- **Kratos's mail goes through the app** (built in #222): Kratos's courier has an HTTP delivery strategy, which posts each message to a URL instead of speaking SMTP [verified-live, #222]. It points at `api`'s internal listener (§2.7), `POST /internal/kratos/courier`, with the webhook's header secret. The app then:
  - drops messages to placeholder and suppressed addresses (§3.2): Kratos posts for a placeholder address it holds [verified-live, #222];
  - renders them from its own templates (`kratos_recovery_code`);
  - logs them in `notification_log` (with a `status`, and as the dedup key an HMAC of the message under `KRATOS_WEBHOOK_SECRET`: never the code or the mail, and a 6-digit code can't be recovered from the key without the secret, which isn't in the database), and sends them as it sends everything else.
- **What Kratos posts** [verified-live, #222]: `recipient`, `subject`, `body`, `html_body`, `template_type` (`recovery_code_valid` is the only one with our config), `message_type`, `request_headers` and `template_data` (`to`, `recovery_code`, `identity`, `request_url`, `transient_payload`, `expires_in_minutes`: 15). The body is a JsonNet template, `ory/kratos/courier.jsonnet`, which keeps only what the app needs. An unknown address gets no post (`notify_unknown_recipients: false`).
- **Retries** [verified-live, #222]: a non-2xx answer is retried about once a second (the courier's `pull_wait`), `courier.message_retries` times (default 5), and the message is then `abandoned` for good. The config raises it to 300, about 5 minutes, so an `api` restart doesn't lose recovery mail. The app answers 502 only when its own send fails, and releases the log entry so the retry sends; drops answer 200. Only a finished message is a duplicate. A retry that arrives while an earlier attempt is still sending gets a 503 and keeps retrying: answering it 200 would have Kratos mark the message sent, and lose it if that send then failed. A claim older than 2 minutes (`courier.STALE_CLAIM`, longer than any send: Resend's client times out after 30 s) was left by an `api` that died mid-send, and the next retry takes it over. The cost is at most one extra copy per 2 minutes while Kratos retries, if a send really did outlive that and succeed, or the `api` died between sending and recording it (`notification_log.claimed_at`, 0022).
- Kratos still decides what to send and when; the app only delivers it. The alternative was SMTP to Resend, with Kratos's templates and none of the above.
- **Dev:** the app's own mail transport gains `SMTP_URL` (dev and CI only, used when Resend isn't configured), so `SMTP_URL=smtp://mailpit:1025` puts every message, Kratos's included, in Mailpit. `ory/smoke.py` and `ory/spikes/recovery/run.py` run Kratos without the app: start Kratos with `KRATOS_COURIER_DELIVERY=smtp` and it mails Mailpit itself.
- **Templates to change:**
  - `doctor_approved.{txt,html}` say "sign in using the username"; they should say the email.
  - The rotation branch of `doctor_invite.*` links to `/doctor-onboarding`; it should carry the setup code and its `/recovery?flow=…` link.
  - **New:** a setup-code template (24h), and Kratos's recovery-code message (15 minutes).

### 3.6 UI

**Recommended: custom screens on `@ory/client-fetch`** (D10).
- **Why:** the app has a design system, Storybook and a Sinhala translation branch. Kratos UI messages carry numeric IDs that map into `frontend/src/lib/error-codes.ts`.
- **Screens:** login (email + password, plus institution buttons later), recovery (email → code, or a setup link's code), settings (password; SSO links later), an error page, and logout. None of the app's own forms take a password any more.
- **The renderer is small** [verified-live, Phase 0, by hand]. With our config, login, settings and recovery produce only four node kinds: a hidden `csrf_token` input, a text input (`identifier`, recovery `code`), a password input and a submit button. Messages come on the flow and on nodes. The IDs seen so far, which need Sinhala and Tamil copy: `4000006` (wrong credentials), `4000031` (password too similar to the email), `4000034` (password found in breaches), `4060006` (recovery code invalid or used), `1050001` (settings saved).
- **`@ory/client-fetch` must send `Accept: application/json`** (`new Configuration({headers: …})`). Without it, Kratos answers browser-flow calls with a 303 to the UI page instead of JSON [verified-live, v1.22.66].
- **Ory Elements isn't worth it:** `@ory/elements-react` is Apache-2.0 and supports React 19, but `@ory/nextjs` documents only Ory Network/OEL and calls its middleware not for production ([README](https://github.com/ory/elements/blob/main/packages/nextjs/README.md)), and the renderer above is a day's work.
- **Start Kratos flows by navigating, not by `fetch`.** A JSON request that starts a login while a Kratos session exists gets 400 "valid session detected" [verified-live]. A browser navigation with a `login_challenge` lets Kratos hand the existing session to Hydra.

### 3.7 Throttling recovery and login (required before cutover)

**The problem** [verified-live, security review]:
- Kratos allows 5 wrong recovery codes per flow, then kills the flow. Nothing stops an attacker from opening a fresh flow, which issues a fresh 6-digit code.
- One sequential client managed about 130 guesses a second. That finds a code in about 2 hours on average, and faster in parallel.
- A correct code gives a Kratos session and a privileged settings flow, so the attacker sets a password and signs in.
- Placeholder addresses make it silent, because nobody ever sees the codes.
- For real mailboxes, the same loop sends about 25 mails a second through Resend. That floods the victim and risks suspension of the sender that also carries doctor invites.
- Login has no lockout either: 60 wrong passwords in a row all got a plain 400, paced only by bcrypt at about 3.6 a second.
- Self-hosted Kratos has no built-in rate limiting [inferred; [issue #3037](https://github.com/ory/kratos/issues/3037)].

**Design:**
1. **Recovery is public, as Kratos intends,** and limited at Caddy. An earlier design let only the app start recoveries, through admin codes, so it could throttle them per address. It can't work: an expired admin-issued flow, opened on the public recovery path, comes back as a fresh public flow, and a live one accepts another address given a `csrf_token` from any login flow. Only turning off the code method stops that, and that also turns off setup codes [verified-live, Phase 0]. Neither is a takeover on its own, since the code goes to the owner's mailbox, but each reopens unthrottled code guessing.
2. **Per-IP limits at Caddy,** past which it answers 429 with `Retry-After`; GETs aren't limited [verified-live, Phase 0]:
   - the login POST (`/.ory/kratos/public/self-service/login`), 30 a minute;
   - the recovery POST (`…/self-service/recovery`), which both mails a code and checks one, 10 a minute;
   - the settings POST, 10 a minute.
   - Only POSTs: Kratos takes a recovery code, a password or a settings change only by POST, and refuses a GET carrying one (`Unable to decode body because HTTP Request Method was "GET" but only [POST] are supported`, the right code included) [verified-live, Kratos v26.2.0, #251's review].
   - The stock image has no rate limiting. `ory/spikes/caddy/Dockerfile` builds Caddy 2.10.2 with `github.com/mholt/caddy-ratelimit` v0.1.0. See the `rate_limit` block in `ory/spikes/subpath/Caddyfile`.
   - Clinic staff often share one public IP, so the limits are generous; watch for 429s. The limits run before routing, so refused requests count too. Behind a CDN or another proxy, key on `{client_ip}` with `trusted_proxies` set, not `{remote_host}`.
3. **A global cap on the recovery POST** (30 a minute across all IPs, keyed on a fixed string), so an attacker spread over many addresses can't guess codes or flood a mailbox [verified-live, Phase 0: a second client address was cut off by the cap before its own limit].
   - **Bound:** a flow dies after 5 wrong codes, and each new flow needs a POST that mails the owner a new code [verified-live]. About 500,000 guesses find a 6-digit code on average, so at 30 POSTs a minute that's roughly two weeks and about 100,000 mails to the victim, who would notice long before.
   - **Cost:** an attacker who keeps the cap saturated blocks recovery and setup-code redemption for everyone. Login isn't affected, and Caddy logs every 429 (§8.7).
4. **Cross-site writes are refused at Caddy** (§2.5).
5. **The app's own limits** (the setup token, `routers/setup.py:9-11`) and the audit trail need the real client IP. Since #222 the api runs as `python -m app.serve` (two uvicorn servers, `app/serve.py`); uvicorn trusts forwarded headers only from `FORWARDED_ALLOW_IPS` (default `127.0.0.1,::1`), so behind Caddy every request, and every `auth_events.ip`, would come from Caddy's address. **Done (#236):** Caddy has fixed IPv4 and IPv6 addresses on the compose `edge` network, and `api` sets `FORWARDED_ALLOW_IPS` to those two only; IPv6 on `edge` keeps IPv6 clients' own addresses.
   - **Done (#239):** production's Caddyfile (`deployment/ansible/templates/Caddyfile.j2`) carries the allowlist (§8.5), the cross-site check (§2.5) and these limits, set from `caddy_rate_limits` in `group_vars`. It departs from the spike's in three ways, found in review [verified-live, rehearsal]:
     - **Only writes the allowlist lets through count,** so a cross-site page a staff member opens can't use up the clinic's shared limit with POSTs that are refused anyway.
     - **Each client's own limit is checked before the global cap,** in a separate `rate_limit` block. In one block `caddy-ratelimit` v0.1.0 checks the most permissive zone first, so the global cap took a slot even for a request the client's own limit then refused: one address could fill it alone.
     - **An IPv6 client is keyed by its /64,** since one host usually holds a whole /64 (the firewall admits IPv6). A `map` on `{remote_host}` turns each RFC 5952 address into its /64; IPv4 addresses stay as they are. It needs the Caddy build from #235: the playbook checks the rendered file with `docker_image_caddy` before it replaces the live one, so with stock Caddy the deploy stops and the old Caddy keeps serving. The Caddyfile's checksum is a label on the container, so a changed Caddyfile recreates Caddy alone. Rehearsed: `probe.py` passes against it with limits of 5, 3 and 5, and the smoke passes through it with the production limits. Two addresses in one IPv6 /64 share a limit.
6. **Residual risk:** per-account login lockout isn't available in Kratos OSS. Per-IP limits and bcrypt's cost are the defence until MFA (D11).

**Minor, same area:** a wrong password on a disabled identity gets the generic 400, but the right password gets a 401 with no message, so password spraying can tell which disabled accounts have which password [verified-live]. The per-IP limits blunt this.

### 3.8 First-run setup (D29)

Today the setup token works as a login: `/setup/verify-token` returns a 15-minute setup JWT, and `/setup/initialize` ends by minting the sys-admin's app cookie (`routers/setup.py:172-266`) [code]. Both are the app doing authentication, which D28 rules out. So the token does one thing: it names the sys-admin. Signing in is Kratos's job, for the sys-admin as for everyone else.

```text
unclaimed ──claim(token, settings, email)──▶ claimed ──sys-admin's first sign-in──▶ ready
only /setup is open                          the token can still re-issue the code    /setup answers 409
                                             or correct the email                     (except /setup/status)
```

`system_config.initialized_at` marks the claim, as it marks initialization today; a new `setup_completed_at` marks ready.

1. **Deploy**, unattended, on every boot, safe to repeat:
   - migrations for the app, Kratos and Hydra;
   - the `hydra-client` job registers `haputele-web` (§2.6);
   - `api` builds the permission registry from its routes, and a migration seeds the built-in roles (#215);
   - until setup is complete, the entrypoint keeps a setup token in the log and `/data/setup-token`, as `scripts/bootstrap_setup_token.py` does today before initialization.
2. **Claim**, the only step that uses the token:
   - `/setup/status` reports the state and, until setup is complete, whether Kratos's admin API answers and the OIDC client exists. The wizard won't start a claim until both do, so a claim can't fail halfway on a stack that's still starting.
   - `/setup/verify-token` only checks the token, so the wizard fails fast before the long form. There is no setup JWT: the wizard keeps the token in memory and sends it with each setup call.
   - `POST /setup/claim` takes the token, the institute settings, the timezones, the consent version and the sys-admin's email, with no password. The backend creates a password-less identity, commits the sys-admin account and `system_config` in one transaction (deleting the identity if that fails), and issues a setup code (24h). The wizard shows the code once and continues to Kratos's recovery page. It's never emailed (D25).
   - **A retried claim is safe.** Registration is off, so only the backend creates identities. One with the sys-admin's email and no account is a leftover from a failed claim: the backend ends its sessions and deletes it, then creates a fresh one. Deleting rather than adopting it takes any password or setup code it held with it, since Kratos can't revoke a code (§3.3). One that belongs to an account gets 422 `setup_email_taken`. If the code can't be issued after the claim commits, the claim stands and the wizard offers a re-issue. [code, #223]
   - **One change to the sys-admin's identity at a time.** The claim, a re-issue and the emergency command hold a Postgres advisory lock (the setup lock) from start to finish, across their commits. The sys-admin's first sign-in takes the same lock before it writes anything, then completes setup only if its session is still current: the account still has the identity it signed in through, at the `session_version` it was minted with. Otherwise the sign-in fails as expired and setup stays claimed. A re-issue first deletes any identity under the email that no account holds, so one a timed-out Kratos call left doesn't block the next try. [code, #223]
   - **The token stays valid until the first sign-in,** not just until the claim. Otherwise a mistyped email or a closed tab would need shell access to fix. While the system is claimed, `POST /setup/reissue` (the token, and optionally a corrected email) issues a new code. It first ends the identity's sessions and invalidates any password set with the old code, as a reset does (§3.3).
3. **First sign-in:**
   - The callback, signing in the sys-admin while `setup_completed_at` is null, sets it, consumes the token and deletes the file.
   - The sys-admin lands on a getting-started checklist in the normal admin screens: review roles (#215), create admin and health worker accounts with setup codes (§3.3), and later connect institutions (§9). It replaces the wizard's operating-accounts stage. Those actions need a session, and the only session now comes from Kratos, so they get the same permission checks and audit as any later change.

**The gate** (`middleware/setup_gate.py`):
- unclaimed: only `/setup/*`, as today, plus the paths that are always open (health, docs, webhooks);
- claimed: `/auth/*` and the internal listener's Kratos hooks (§5.2(q)) open too, so the sys-admin can sign in; everything else still answers 409 `setup_required`;
- ready: everything opens, and `/setup/*` other than `/setup/status` answers 409 `setup_already_completed`.

**Emergency access.** If the only sys-admin is locked out (they left, have no mailbox, or have a placeholder address), nobody in the app can help: only the sys-admin manages admins and itself (#215). So add a server command, `docker compose exec api python -m app.scripts.sysadmin_setup_code [--email …]`:
- it runs a reset on the sys-admin (§3.3), after changing their login email if `--email` is given, and prints a setup code and its link;
- it records an `auth_events` row with actor `cli` (§8.7);
- it refuses on an unclaimed system, where the setup token is the way in.

It's deliberately not a web endpoint. Shell access to the server is the trust the setup token already relies on, since the token is read from the server's log or disk.

**With another identity provider:** the core of the claim is attaching the sys-admin role to an identity. With Kratos, the backend creates that identity and a setup code. With a provider that already holds the users (§9), the claim would run the other way round: the operator signs in first, then enters the token, and the callback attaches the role to that identity. Only `IdentityProvider` and the claim's first half change.

**Cutover is the same procedure** (§7): production is empty then, so cutover day is reset, deploy, claim. Fresh installs and cutover share one path to test.

---

## 4. Responsibility inventory

**K** = Kratos, **H** = Hydra, **A** = app, **K+A** = the app decides and calls the Kratos admin API.

| # | Responsibility | Where today [code] | After | Notes |
|---|---|---|---|---|
| 1 | Password hashing and storage (bcrypt `$2b$12$`) | `security.py:23-61`, `models.py:31` | K | Nothing is imported. Kratos uses bcrypt, cost 12, which is light on memory (§8.5). |
| 2 | Password policy (min 10, weak list, no edge whitespace) | `services/credentials.py:43-116`, `frontend/src/lib/credentials.ts` | K | Every password is chosen in a Kratos flow (D28), so Kratos's policy applies to all of them: `min_password_length: 10`, the breached-password check and the similarity-to-email check [verified-live, Phase 0]. The app's password rules and their frontend mirror go, with the username rules. |
| 3 | Login | `routers/auth.py:55-80`, `frontend/src/app/login/page.tsx:77-88` | K + H (flow), A (UI) | By email, case-insensitive. The local login is deleted. |
| 4 | Post-login checks: disabled, doctor rejected, inactive or pending (`post_login_gate`, Phase 1) | `routers/auth.py:28-52` | A | In the callback, then on every request through `sv` and `disabled_at`. |
| 5 | Session issuance (HS256 JWT, 8h, HttpOnly cookie) | `security.py:64-77,107-138`, `config.py:49-59` | A | Unchanged cookie (`sv` and `typ` since Phase 1), minted in the callback, with `exp` capped by `auth_time`. |
| 6 | Session validation per request | `deps.py:70-103` | A | Unchanged. Since Phase 1 it reads the account once per request, for `sv`, role and `disabled_at`. |
| 7 | Logout and server-side revocation | `routers/auth.py:82-92`; `services/sessions.py` (`sv++`, Phase 1) | A + H + K | Hydra logout also ends the Hydra and Kratos sessions. |
| 8 | CSRF for the API | `security.py:97-104`, `deps.py:40-53`, `generated-api-client.ts:36-44` | A | Unchanged; the cookie is minted in the callback. |
| 9 | Role checks and management rights | `deps.py:106-112`, `routers/accounts.py:67-84` | A | Unchanged. |
| 10 | Record-ownership checks | `routers/appointments.py:57`, `availability.py:29`, `consultations.py:29`, `attachments.py:52`, `preconsult.py:201`, `services/capture.py:95-103` | A | Unchanged; `username` stays the key. |
| 11 | Sys-admin singleton | `alembic/versions/0006_system_init.py:63-64` | A | Unchanged. |
| 12 | First-run setup token and bearer JWT | `scripts/bootstrap_setup_token.py`, `routers/setup.py:61-98,153-169`, `middleware/setup_gate.py` | A | The token stays, valid until the sys-admin's first sign-in; the bearer JWT goes; the gate gets a third state (§3.8). |
| 13 | Sys-admin creation at `/setup/initialize` | `routers/setup.py:172-266` | K+A | Becomes `/setup/claim`: a password-less identity and a setup code; no app cookie (§3.8, D14). |
| 14 | Operating-account roster, create, profile edit | `routers/accounts.py:134-313` | A + K+A | Adds `email`; drops the typed username. |
| 15 | Admin password reset | `routers/accounts.py:320-355`, `routers/doctors.py:805-811` | K+A | `sv++`, end sessions, replace the identity, issue a setup code (§3.3). Who may reset whom is unchanged. |
| 16 | Sys-admin changes own password (no current-password check today) | `routers/accounts.py:255-273`, `frontend/src/components/sysadmin/self-account-form.tsx:35` | K | Settings flow with a privileged session. The app's self-reset path is removed at cutover. |
| 17 | Disable / enable | `routers/accounts.py:357-387`, `models.py:33-37` | A + K+A | `disabled_at` and `sv++`, plus identity `inactive`. |
| 18 | Hard delete of an operating account | `routers/accounts.py:390-423` | A then K | The reference check covers `CaptureSession.created_by` since Phase 1. |
| 19 | Legacy doctor create, with or without password | `routers/doctors.py:114-208` | K+A | Always a setup code; no password field. |
| 20 | Rotation invite and reissue | `routers/doctors.py:211-226,495-525`, `services/doctor_invites.py:58-85,254-284`, `routers/doctor_onboarding.py:140-150` | K + A | A setup code; the app emails it through Resend. |
| 21 | New-doctor invite by email | `routers/doctors.py:229-341`, `services/doctor_invites.py:88-234` | A | Unchanged. |
| 22 | New-doctor onboarding submit | `routers/doctor_onboarding.py:152-197`, `services/doctor_invites.py:287-379` | K+A | No username or password field; the page continues into Kratos with a setup code. |
| 23 | Approve, reject, reapply | `routers/doctors.py:344-492` | A (+K on reject) | Reject deletes the identity. |
| 24 | Deactivate a doctor | `routers/doctors.py:847-857` | A (+K, D4) | |
| 25 | Purge a rejected doctor | `routers/doctors.py:860-899` | A + K | Must also delete any identity, or PII stays in Kratos. |
| 26 | Doctor email change by admin | `routers/doctors.py:779-834` | K+A | It changes the doctor's login. |
| 27 | Transactional mail and suppression list | `services/email.py:79-186` | A | Unchanged. |
| 28 | `/auth/me`, `/sysadmin/me` | `routers/auth.py:95-97`, `routers/sysadmin.py:41-55` | A | Unchanged. |
| 29 | Frontend bootstrap, logout, 401 redirect | `frontend/src/lib/auth.tsx:58-107`, `generated-api-client.ts:46-55` | A | Logout navigates to `{redirectTo}`. |
| 30 | LiveKit identity `hw-{username}` | `routers/preconsult.py:186-206` | A | Unchanged. |
| 31 | Rate limiting on login, setup and recovery | none (`routers/setup.py:9-11` TODO) | proxy (+ A for the setup token) | Required before cutover (§3.7). |

**Covered from the closed PR #170** (doctor password recovery):
- **15-minute recovery with the same response for unknown addresses:** Kratos recovery by code, with `lifespan: 15m` and `notify_unknown_recipients: false` [verified-live]. PR #170's per-IP limiter becomes §3.7.
- **A password change logs out every device:** the `revoke_active_sessions` hook, plus `sv++` from the webhook and from admin resets.
  - A newer recovery code doesn't cancel an older one; each lasts until it expires [verified-live].
- **Self-service change with the current password:** the settings flow with a privileged session.
- **Per-request disabled check:** `current_user`.
- **Reject passwords over 72 bytes:** Kratos's bcrypt hasher rejects them ([src](https://github.com/ory/kratos/blob/v26.2.0/hash/hasher_bcrypt.go)).
- **Dropped by decision:** recovery only to verified emails. Emails are never verified (§3.2).

---

## 5. Implementation spec

### 5.1 Configuration

**Already in `ory/` and verified live:**
- **Kratos:**
  - the email-only identity schema, with verification disabled;
  - registration and the profile and link methods disabled;
  - recovery by code, 15 minutes, with the `revoke_active_sessions` hook;
  - settings: `privileged_session_max_age: 5m`, and `revoke_active_sessions` after a password change;
  - bcrypt cost 12; `session.lifespan: 8h`; courier to Mailpit;
  - `oauth2_provider.url: http://hydra:4445` with `override_return_to: true`.
  - **Finding:** `override_return_to` requires Hydra's public URL in `selfservice.allowed_return_urls`. Without it, the login flow returns 400 `self_service_flow_return_to_forbidden`.
- **Hydra:**
  - `urls.login`, `urls.consent`, `urls.logout`, `urls.error` and `urls.post_logout_redirect`;
  - `urls.identity_provider.url: http://kratos:4434`, so logout through Hydra ends the Kratos session;
  - `oauth2.pkce.enforced: true`; public subject identifiers.

**To add with Phase 2:**
- **Kratos webhook:** a `web_hook` to `http://api:8001/internal/kratos/events`, in `flows.settings.after.password.hooks` and `flows.recovery.after.hooks`, **after** `revoke_active_sessions`. `ory/spikes/webhook/hooks-async.yml` is the verified shape.
  - Authenticate it with `auth: {type: api_key, config: {name: X-Kratos-Webhook-Secret, value: …, in: header}}`.
  - The JsonNet body is `{event, identity_id: ctx.identity.id}`; Kratos sends it as written, with the secret header [verified-live].
  - **Make it asynchronous** (`response.ignore: true`) [verified-live, Phase 0]. A synchronous hook that fails (500, or `api` unreachable) is retried 3 times, then:
    - the password is already saved, but the hook chain stops, so `revoke_active_sessions` never runs and other devices stay signed in;
    - the user gets a 400 whose message leaks the internal webhook URL;
    - a recovery code fails outright, with no session, so a user can't recover while `api` is down.
  - Asynchronous, the user always succeeds and the revocation always runs. A failing webhook gets **3 attempts, at about 0, 1 and 3 seconds**, then nothing; a retry survived a short outage of the receiver [verified-live, Phase 0]. A longer outage loses it, so the reconcile job (§5.2(r), D26) is the guarantee.
  - The URL is `api`'s internal listener on port 8001, which Caddy never proxies (§2.7).
- **Courier delivery (§3.5):** `courier.delivery_strategy: http` to `http://api:8001/internal/kratos/courier`, with the same header secret, the body `ory/kratos/courier.jsonnet`, and `message_retries: 300` [verified-live, #222]. `COURIER_DELIVERY_STRATEGY=smtp` in Kratos's env switches back to Mailpit for runs without the app.
- **The webhook fires after `revoke_active_sessions` in recovery too** [verified-live, #222], and `recovered` comes when the code is redeemed, not when the password is chosen: the settings flow that follows sends `password_changed`.
- **Hydra handler URLs (D18):** `urls.consent` → `http://localhost:3000/api/auth/consent` and `urls.logout` → `http://localhost:3000/api/auth/logout/challenge`. Done in #221.
- **Error page:** `flows.error.ui_url` and Hydra `urls.error` point at `/error`. If the Next.js route has to move (see §5.3), change both.

**`api` service env:**

| Variable | Dev value or purpose |
|---|---|
| `KRATOS_ADMIN_URL` | `http://kratos:4434` |
| `HYDRA_ADMIN_URL` | `http://hydra:4445` |
| `KRATOS_PUBLIC_URL` | `http://kratos:4433`, internal; only for `whoami` when `/recovery` ends a shared computer's Kratos session (§8.5) |
| `HYDRA_PUBLIC_INTERNAL_URL` | `http://hydra:4444`, for the token endpoint and JWKS. The issuer host isn't reachable from inside the container. |
| `OIDC_ISSUER` | `http://localhost:4444/` |
| `OIDC_CLIENT_ID` | `haputele-web` |
| `OIDC_CLIENT_SECRET` | secret |
| `OIDC_REDIRECT_URI` | `http://localhost:3000/api/auth/callback` |
| `OIDC_POST_LOGOUT_REDIRECT_URI` | `http://localhost:3000/login` |
| `OIDC_EXTRA_REDIRECT_URIS` | `http://localhost:8000/auth/callback`, dev only (§2.6) |
| `KRATOS_WEBHOOK_SECRET` | secret, sent by Kratos's webhook and courier; must match `ory/kratos/kratos.yml`, where dev hard-codes it (the `app_secret` anchor), so dev leaves it at the compose default. Phase 3 templates both from one secret. Empty: the internal endpoints answer 503 |
| `INTERNAL_HOST`, `INTERNAL_PORT` | `0.0.0.0`, `8001`: the internal listener (§2.7) |
| `SMTP_URL` | dev and CI only: `smtp://mailpit:1025`, used when Resend isn't configured (§3.5) |
| `IDENTITY_RECONCILE_INTERVAL_SECONDS`, `…_ORPHAN_GRACE_MINUTES`, `…_MAX_ORPHAN_DELETES` | `300`, `60`, `25` (§5.2(r)) |
| `KRATOS_SESSION_LIFESPAN_MIN` | `480` |
| `PLACEHOLDER_EMAIL_DOMAIN` | `haputele.local` (D24) |

**Prod (#237):** `deployment/ansible/files/docker-compose.prod.yml` sets `OIDC_ISSUER` (Hydra's public sub-path, §2.7), `OIDC_CLIENT_SECRET` (a secret, §8.3), `OIDC_REDIRECT_URI` and `OIDC_POST_LOGOUT_REDIRECT_URI` on the real origin, `OIDC_EXTRA_REDIRECT_URIS` empty, `HYDRA_PUBLIC_INTERNAL_URL`, `HYDRA_ADMIN_URL`, `KRATOS_ADMIN_URL` and `KRATOS_PUBLIC_URL` on the internal networks, and `KRATOS_SESSION_LIFESPAN_MIN`, which `kratos.yml.j2` renders into Kratos's `session.lifespan` from the same value. `api` logs a warning at startup while `COOKIE_SECURE` is on and `OIDC_REDIRECT_URI` is still `localhost`. The CSRF origin check already accepts `FRONTEND_BASE_URL`'s origin, which prod does set (§2.5). `backend/tests/test_ory_prod_config.py` keeps the production configs, compose file and `.env` in step with dev.

**Frontend build:** `NEXT_PUBLIC_KRATOS_PUBLIC_URL` is inlined at build time, but `frontend/Dockerfile:18-21` and `docker.yml:334-339` pass only the API URL and timezone. Default it to the relative `/.ory/kratos/public`, and add a build arg for dev.

### 5.2 Backend, file by file

- **(a) `requirements.txt`**
  - Move `httpx` to runtime.
  - Use `PyJWT[crypto]`, since RS256 and `PyJWKClient` need `cryptography`.
  - No Ory Python SDK: the PyPI clients lag at 25.4.0, and about 15 endpoints are needed, so write thin httpx clients.
- **(b) `config.py`:** add the env settings above. `JWT_SECRET` and `JWT_EXPIRE_MIN` stay: they sign the app cookie and `oidc_tx`.
- **(c) `security.py`**
  - Phase 1 (done) added `sv`, `typ` and the required claims. Phase 2 adds `expires_at=None` to `create_token`, for the `auth_time` cap.
  - Add helpers for the per-`state` `oidc_tx_<prefix>` cookie (10 min, HttpOnly, Lax, `typ: "oidc_tx"`, deleted once used) and the `oidc_idt` cookie (`Path=/api/auth/`).
  - `clear_session_cookies` also clears `oidc_idt`.
  - `hash_password`, `verify_password` and the `bcrypt` dependency are deleted, along with their callers in `auth.py`, `accounts.py`, `doctors.py`, `setup.py`, `doctor_invites.py` and `demo_invite.py`.
- **(d) `deps.py`:** done in Phase 1. `current_user` reads the account once and checks `sv`, role and `disabled_at` (`deps.py:70-103`). `require_role` is unchanged.
- **(e) `models.py`**
  - **Phase 1 (done):** `Account.session_version`, random at creation, so a recreated username can't match an old token.
  - **Phase 2:** `Account` adds `email` (nullable, lowercased, partial unique index `WHERE email IS NOT NULL`), `kratos_identity_id` (UUID, nullable, unique), `setup_code_issued_at` and `setup_code_expires_at`, and `sessions_revoked_at` (stamped by `services/sessions.revoke_sessions`, read by the reconcile job), and drops `password`. `SystemConfig` adds `setup_completed_at` (§3.8). New `AuthEvent` (`auth_events`, §8.7).
- **(f) Alembic** (head is `0019`). Schema only; no data is migrated. Phase 2 adds one revision per sub-issue, numbered in the order they merge into the integration branch:
  - `0019_account_session_version` (Phase 1, done);
  - `0020_account_email` (#219): `accounts.email`, and `doctor.email` widened to 320;
  - then #220's identity and setup-code columns (`0021_account_identity`), #222's `0022_kratos_events` (`accounts.sessions_revoked_at`, `auth_events`, `notification_log.status`), #223's `setup_completed_at` (`0023_setup_completed`) and #224's drop of `accounts.password` (`0024_drop_account_password`);
  - the institutions revision (SSO-1) after them.
- **(g) New `services/identity.py`**
  - **`IdentityProvider` protocol:** `create(email, active)`, `set_email`, `set_active`, `delete`, `revoke_sessions`, `issue_setup_code(expires_in)`, `end_browser_session(cookie)`. No method takes or writes a credential (D28).
  - `set_email` writes `accounts.email`, and `doctor.email` for a live doctor.
  - **Implementations:** `OryIdentityProvider` (the Kratos admin API) and `FakeIdentityProvider` (tests).
  - **Exceptions:** `IdentityConflict` (→ 422 `email_taken`) and `IdentityUnavailable` (→ 503).
  - Exposed as a FastAPI dependency, so tests can override it.
  - **`OryIdentityProvider` calls:**
    - `POST /admin/identities`, then write back `kratos_identity_id`;
    - `end_browser_session`: `GET /sessions/whoami` on the public API over the internal network with the browser's `ory_kratos_session` cookie, then `DELETE /admin/sessions/{id}` for that one session [verified-live, #220];
    - `PATCH /admin/identities/{id}` on `/state` or `/traits/email`;
    - `DELETE /admin/identities/{id}`, treating 404 as success;
    - `DELETE /admin/identities/{id}/sessions`, plus Hydra `DELETE /admin/oauth2/auth/sessions/login?subject={id}`;
    - `POST /admin/recovery/code`.
- **(h) New `services/oidc.py`**
  - `start(next)` and `exchange_code(code, verifier)`;
  - `safe_next(value)`: reject `\` and control characters, parse the value, require an empty scheme and netloc and a path starting with `/`, then redirect to the configured app origin plus that path. "Starts with `/` and not `//`" alone lets `/\evil.example` through, which browsers treat as `//evil.example`;
  - `verify_id_token(idt, nonce)`: RS256/ES256, audience, issuer, required `exp`, `iat`, `sub` and `auth_time`, and a constant-time nonce compare;
  - `end_session_url(idt, state)`;
  - a `HydraAdmin` client for consent, logout and login-session revocation.
- **(i) `routers/auth.py`**
  - `post_login_gate(db, acct)` exists since Phase 1 (with D4); the callback calls it.
  - `POST /auth/login`, the local password login, is deleted.
  - **New endpoints:**

    | Endpoint | Behaviour |
    |---|---|
    | `GET /auth/login?next=` | Set `oidc_tx` and 302 to Hydra. |
    | `GET /auth/callback` | Check `state`, exchange the code, verify the ID token, look up the account by `sub`, run the gate. On failure, revoke sessions and 303 to `/login?error=<code>`. On success, mint the app JWT, CSRF and `oidc_idt` cookies for the ID token's subject, replacing whatever session the browser held, and 303 to `next` (through `safe_next`). An unknown `sub` is refused (`account_not_found`): a password reset replaces the identity (#220), so the account is found only by its current `kratos_identity_id`, and the subject is kept nowhere else. Every outcome clears that sign-in's `oidc_tx` cookie. A refusal also clears the app's cookies, but only when that `oidc_tx` was valid: the callback, consent and logout handlers are GETs any site can link to, and must not sign anyone out on their own. |
    | `GET /auth/consent` | If the client is `haputele-web`, accept with `grant_scope ∩ {"openid"}`, `remember=true` and `preferred_username`. Otherwise reject with `consent_required`. |
    | `GET /auth/logout/challenge` | Accept if `rp_initiated` and the client is ours; otherwise reject and redirect to `/login`. |

  - `POST /auth/logout` requires the CSRF check but not `current_user` (§2.4), and returns `{redirectTo}` instead of 204 (`null` without an `oidc_idt` cookie).
  - `GET /auth/me` is unchanged.
- **(j) `routers/setup.py` and the callback** (§3.8):
  - `/setup/status` returns the state and, until setup is complete, whether Kratos and the OIDC client are ready;
  - `/setup/verify-token` only checks the token; `_mint_setup_session`, `_require_setup_session` and the setup JWT go, and the other setup calls take the token itself;
  - `/setup/initialize` becomes `/setup/claim`: an email instead of a username and password; the identity (replacing a leftover), then the DB transaction, then a setup code; no app cookie (D14);
  - new `/setup/reissue`, while claimed;
  - the callback completes setup on the sys-admin's first sign-in.
- **(k) `services/doctor_invites.py`**
  - `issue_rotation` issues a setup code and records a `DoctorInvite` with `token_hash=sha256("kratos-flow:"+flow_id)`.
  - `consume_rotation` is deleted; the webhook calls `mark_rotation_consumed`.
  - `consume_new_doctor`: S3, then Kratos create (no password), then DB commit, then a setup code for the browser; compensate with an identity delete.
- **(l) `routers/doctor_onboarding.py`:** the rotation branches return 404; rotation links go to `/recovery?flow=…`. The submit schema drops `username` and `password`.
- **(m) `routers/doctors.py`**
  - `create_doctor` and `reissue_invite` use the provider and a setup code. `DoctorCreate.username` (`schemas.py:87`) and its password field go; the username is derived.
  - `reject`: `sv++`, set `accounts.email` and `kratos_identity_id` to NULL, then delete the identity and revoke sessions.
  - `update_doctor`: the password field goes, replaced by a reset (§3.3); email → `set_email`; `active` → `set_active`.
  - `delete_doctor` (D4): `sv++` + inactive.
  - `purge`: commit, then identity delete + revoke.
- **(n) `routers/accounts.py` and `routers/sysadmin.py`**
  - `AccountRow`, `AccountUpdateIn` and `/sysadmin/me` carry `email` (Phase 2, with the column).
  - `create`: email and role; derive the username (D23); provider then commit, compensating on failure; then a setup code, shown or emailed (D25).
  - `reset`: `sv++`, commit, then revoke, replace the identity, and a setup code.
  - `disable` / `enable`: `sv++` on disable, commit, then `set_active`.
  - `delete`: commit, then identity delete.
  - The `_self_editable_account` password path is removed (§4, row 16).
- **(o) `middleware/setup_gate.py`:** three states instead of two (§3.8).
- **(p) `services/credentials.py`:** the password rules (`NewPassword`, the 72-byte cap, the weak list) go, since the app no longer takes passwords; Kratos's policy replaces them (§4, row 2). Drop the username rules too, and add `NewEmail` (lowercased, ≤ 320): `EmailStr`, except that addresses at exactly `PLACEHOLDER_EMAIL_DOMAIN` pass through a targeted rule (§3.2). Use it everywhere an email is accepted, including `DoctorBase.email` (`schemas.py:76`) and `DoctorUpdate.email` (`schemas.py:191`).
- **(q) New `routers/internal_hooks.py`,** mounted only on the internal listener (port 8001, §2.7): `POST /internal/kratos/events` and, with the HTTP courier, `POST /internal/kratos/courier` (§3.5), with a constant-time-compared header secret.
  - `password_changed` and `recovered` → `sv++`; then, if the identity's password is newer than the code's issue, `mark_rotation_consumed` and the end of "awaiting setup" (§3.3: `recovered` alone comes before a password is chosen).
  - Handlers are idempotent and don't trust the payload: they re-read the identity from Kratos by ID, so a replayed call can at most sign a user out again.
- **(r) Scripts:**
  - `ensure_oidc_client.py` (§2.6);
  - `identity_reconcile.py`, every 5 minutes (D26). The webhook gives up after about 3 seconds (§5.1), so this is what guarantees `sv++` after every password change: it pages through `GET /admin/identities` (`Link` headers) and bumps `sv` when `credentials.password.updated_at` is newer than the account's `accounts.sessions_revoked_at` (Alembic `0022`, #222). The list carries credentials only when `include_credential` names a type [verified-live, #222]. It names `code`: naming `password` would also return every `hashed_password`, while `code` returns the password credential's timestamps without any config [verified-live, #276]. The field moves on every recovery and settings change, and on any change of the email trait, PATCH included, since the email is the password's identifier; a PATCH of `state` and an admin recovery code leave it alone [verified-live, #222]. An admin `PUT` of a password recreates the credential, `created_at` included, so it reads as never written [verified-live, #222]; the app makes none. The app writes no password (a reset replaces the identity, #220), but its email changes move the field, so every one goes through `kratos_events.write_email`: it reads the identity first and applies both rules (sessions, "awaiting setup") to what it finds, so the write can't hide a real change, then reads it back and stores where the write left the field in `accounts.own_password_write_at` (0022). Only a newer value is someone choosing a password. It has to be read back: Kratos answers the PATCH with the identity as it was before the write [verified-live, #222]. The admin's change and reconcile's restore both do this; reconcile re-reads rather than trusting its listing, which may be minutes old. An email change whose app commit fails puts the old address back in Kratos and records both writes in a commit of its own. A password chosen in the milliseconds between the read and the read-back is taken for the app's write: a missed sign-out or end of "awaiting setup", in a window that narrow. Until the write's commit, Kratos shows a moved field the database doesn't explain. So the write holds the account's row (`SELECT … FOR UPDATE`) from before its first read to that commit, and reconcile, finding a change, takes the row too: it waits, then decides on fresh reads of both. A PATCH whose answer is lost (a timeout) may still have landed. The identity is read again, and if it has the new address, the write is recorded as the app's own. If that read fails too, the next run takes the write for a password, and the app logs an ERROR naming the account. Every identity has a password credential, a password-less one too, and its `created_at` and `updated_at` are equal until it's first written [verified-live, #222]: reconcile reads that as "no password chosen" and revokes nothing, which is what keeps a reset's new identity, younger than the reset's own `sv++`, from looking like a password change [verified-live, #222]. It also puts Kratos's state and email back in line with the app, deletes identities with no account (after an hour's grace, at most 25 a run, re-reading each first: a reset deletes the identity it replaces), and reports accounts whose identity is gone. It never creates, relinks or recreates an identity: an account with none (from before #220, or a reset whose new identity couldn't be created) waits for an admin's reset or retry. Dev runs it as the `identity-reconcile` loop container; production scheduling is Phase 3 (a systemd timer through Ansible, or the same container);
  - `bootstrap_setup_token.py` keeps a token until `setup_completed_at`, not `initialized_at`;
  - new `sysadmin_setup_code.py`, the emergency command (§3.8);
  - `demo_invite.py` switches to the provider. `scripts/demo_seed.py` is deleted rather than ported: it hadn't run since the initial commit (it read a stamp image that was never committed and signed requests with Bearer tokens the API doesn't accept), and it created accounts with passwords. [code, #224]
- **(s) Email templates:** §3.5.

### 5.3 Frontend

- **`app/login/page.tsx`** has four modes (#221):
  - `login_challenge` → open the Kratos browser login flow;
  - `flow` → render it (email and password, institution buttons later), and follow `422 redirect_browser_to`. A refresh flow (§2.3) shows "Welcome back" and the hidden identifier, or "Confirm it's you" when `/settings` asked for it, with "Not you?", which signs out and starts again. A flow that is gone (403, 404, 410) starts a new sign-in;
  - `error=` → show the message for the code, or a generic one for a code it doesn't know, with "Sign in again";
  - otherwise → navigate to `/api/auth/login?next=`, always same-origin (the Next rewrite in dev, Caddy in prod), never `NEXT_PUBLIC_API_URL`: the callback and its cookies live at `<origin>/api/auth/`. A guard in `sessionStorage` stops after 6 starts in 20 seconds and says sign-in keeps starting over, instead of looping.
  - It reads only the allowlisted login paths (§8.5): no `whoami`.
  - Since #223 the sys-admin signs in here too: the setup claim gives them an identity and a setup code.
- **Unchanged:** the 401 → `/login?next=` redirects and the `lib/auth.tsx` bootstrap.
- **`lib/auth.tsx`:** `logout` posts to the same-origin `/api/auth/logout` whatever `NEXT_PUBLIC_API_URL` says, since `oidc_idt` is scoped to `/api/auth/` there, reads `{redirectTo}` and navigates there; with `null` it ends the Kratos session through `POST /auth/kratos/sign-out` (#220) and goes to `/login`. `/recovery` and `/settings` end the app session too before a setup code is redeemed, so a code redeemed on someone else's signed-in browser doesn't leave their app session behind. Pending approval arrives as `/login?error=account_pending_approval`, not as a 403 (`auth.tsx:75-77` treats a 403 as a bootstrap failure).
- **New:**
  - `lib/ory.ts`: the `@ory/client-fetch` `FrontendApi`, `NEXT_PUBLIC_KRATOS_PUBLIC_URL` and `credentials: "include"`;
  - `components/ory/FlowForm.tsx`: a UI-node renderer for inputs, CSRF, OIDC buttons, and message IDs mapped through `error-codes.ts`;
  - pages `/recovery` (starts a Kratos recovery and posts the email, or opens a setup link's flow, then posts the code) and `/settings` (password now, SSO links later), and a Kratos error page. `src/app/error.tsx` is Next's error boundary; if the route can't be `/error`, change both Ory configs (§5.1).
  - **Setup-code flows carry no CSRF node.** The recovery page fetches the flow by ID and posts only the code [verified-live].
- **Account forms:**
  - add an email field (with the public-provider warning and placeholder help from §3.2);
  - the password field goes; the form issues a setup code, shown once with a copy button, or emailed for non-admin accounts with a real address;
  - "Reset password" ends the sessions, invalidates the old password and shows a new setup code;
  - the username field goes;
  - the roster searches and sorts by email as well as name (`accounts-surface.tsx:130,195`).
- **Setup wizard** (`app/setup/page.tsx`, §3.8): two stages instead of three.
  - The token stage checks the token and keeps it in memory; there's no setup session.
  - The configure stage takes the sys-admin's email and no password (`:266-376`), then shows the setup code once with a button into Kratos.
  - On a claimed system, the page offers to re-issue the code or correct the email, given the token.
  - The operating-accounts stage (`:537-640`) moves to a getting-started checklist on the sys-admin's home screen: review roles, create accounts, later connect institutions. #220 removed the stage early, since it needed passwords. #223 built the checklist (`components/sysadmin/getting-started.tsx`) with what exists today: signing in, an admin and a health worker; roles arrive with #215 and institutions with §9.
- **Sys-admin self-service** (`self-account-form.tsx:35`): the password section becomes a link to `/settings`, and an email field is added.
- **Doctor screens:**
  - the onboarding form and the legacy create form (`doctor-form.tsx:46,317-321`) drop the username and password fields; onboarding continues into Kratos with its setup code;
  - `doctor-onboarding/[token]` loses the rotation panel;
  - the admin doctor page gets "Email a new setup code" while awaiting setup, and "Reset password" (#220).
- **Topbar:** an "Account security" link to `/settings`.
- **Copy and error codes:**
  - remove `loginWhitespaceHint` (`credentials.ts:111`);
  - `error-codes.ts:7` says "Incorrect username or password"; it should say email;
  - add the new codes: `session_revoked`, `email_taken`, `account_pending_approval`, and the Kratos message IDs; the password codes (`password_too_long` and the policy codes) go.
- **Also:** regenerate the Kubb client and update the Storybook MSW mocks, both the auth and setup mocks (`frontend/src/stories/scenario.ts:182-255`) and the account mocks (`:733-748`), plus the journey and public stories.

### 5.4 Tests

- **Backend unit suite (~378 tests).** Twenty files log in through `POST /auth/login`, and `conftest.py` seeds `Account` rows with `hash_password`.
  - Add a `login_as(client, username)` fixture that mints `create_token(username, role, sv)` and sets the `session` and `csrf_token` cookies. Per-role client fixtures use it.
  - Add a `fake_identity` provider override, applied after the `client` fixture reload. Account fixtures set `email` and `kratos_identity_id=uuid4()`.
  - **Rewrite:** `test_setup_flow`, `test_sysadmin_account_management`, `test_sysadmin_accounts`, `test_credential_policy_api`, `test_credential_policy_doctor_paths`, `test_doctor_onboarding_api`, `test_doctor_onboarding_status`, `test_doctor_invite_by_email`, `test_doctor_invites_service`, `test_doctor_management`, `test_doctor_esignature_registration`, `test_doctor_setup_and_capture`, `test_account_role_matrix`, and the credentials parity tests (`NewEmail`).
  - **Delete:** `test_security_verify_password.py`, which pins the bcrypt 4.x truncation fallback in `verify_password`.
  - **New**, with a fake Hydra over `httpx.MockTransport` and a locally generated RSA JWKS:
    - `test_oidc_callback.py`: `state`, `nonce`, `iss`, `aud` and `exp` checks; an unknown `sub`; the gates; success with `sv` and an `exp` capped by `auth_time`; an open-redirect `next`;
    - `test_session_revocation.py`, `test_consent_logout.py`, `test_identity_ory.py`, `test_kratos_webhook.py`;
    - `test_auth_token_errors.py`: tampered or expired cookies, a missing `sv`, and an `oidc_tx` token used as a session → 401;
    - `test_safe_next.py`: `//evil`, `/\evil`, control characters, absolute URLs;
    - `test_setup_codes.py`: every path issues one, admin accounts' codes are never emailed, a reset ends sessions and invalidates the old password;
    - `test_setup_claim.py`: the gate in each state, the readiness check, a retried claim replacing a leftover identity, re-issue racing the first sign-in under the setup lock, a re-issue after a Kratos timeout, re-issue and email correction, the token lasting until the sys-admin's first sign-in and no longer, and the emergency command;
    - `test_courier_delivery.py`: placeholder and suppressed addresses dropped, messages logged;
    - a reject → reapply test with the same email;
    - a capture-session delete test → 409.
- **Contract CI job against the real stack** (`db kratos hydra mailpit api`):
  - `tests/contract/test_ory_flow.py` drives `/auth/login` → Hydra → Kratos → consent → callback with an httpx cookie jar.
  - It also covers recovery through the Mailpit API, a disable revoking access, and logout ending the Kratos session.
  - `ory/smoke.py` already does most of this without the app.
  - Start Kratos and Hydra with `docker compose`, not GitHub service containers, because service containers can't override the command.
  - **Done (#253):** `e2e/contract/test_ory_flow.py`, run by `.github/workflows/e2e.yml` (`docs/E2E.md` says how to run it locally). It also claims a fresh stack with the setup token, creates accounts through the app with setup codes shown and emailed, and checks that an identity with no account is refused. The tests play the login page's part and send `/api/*` to the api as the Next rewrite does, so no frontend runs. They can run again on the same stack: the sys-admin then gets a new code from the emergency command.
- **Playwright end-to-end** (new; there's no frontend test runner today), with docker compose:
  - login per role, and logout;
  - a disabled user being kicked out mid-session;
  - recovery via Mailpit;
  - a password change revoking another browser's session;
  - new-doctor invite → onboarding → pending → approve → login;
  - admin "send setup link";
  - first-run setup: claim, setup code, sign-in through Kratos, the checklist;
  - a cross-origin POST being rejected;
  - the SSO cases in §9.4.
  - **Done (#254), except the SSO cases, which came with #264 (§9.4):** `e2e/browser/`, Python Playwright on the contract tests' harness, run by the `browser` job of `.github/workflows/e2e.yml` with the frontend built against `http://localhost:4433` (`docs/E2E.md`). People are made over HTTP; each test drives the pages only for what it checks. A refused sign-in ends the Kratos and Hydra sessions behind it, so an approved doctor signs in with the form again. The cross-origin POST is tried from another site (SameSite=Lax keeps the cookie off: 401) and from another port of localhost, the same site (the Origin check: 403 `csrf_failed`).

---

## 6. Phases, estimate and risks

| Phase | Scope | Person-days |
|---|---|---|
| 0 | **Done** (#212). Dev compose stack, smoke test, and the spikes in Appendix C: sub-paths, the allowlist and the cross-site block behind Caddy, a pinned Caddy build with per-IP and global limits, the admin network, recovery and setup codes in Kratos, webhook failure, cookies through the Next rewrite, and the flow renderer. | 2–3 |
| 1 | **Done** (#211, PR #213). Groundwork with no Ory dependency, shipped to production on its own: `session_version`, the `typ` claim and the `current_user` check; `sv++` at every revoking site (disable, reset, delete, reject, deactivate, purge); `post_login_gate` with D4; logout without `current_user`; `login_as`; Alembic `0019`; the Appendix B bugs. | 3–4 |
| 2 | **Done on integration branch** (#218: #219–#224). The switch, released as one unit (§7.2): `accounts.email` and the identity service; OIDC endpoints with `safe_next`; consent and logout handlers; setup codes everywhere a password was taken; the internal listener, Kratos webhook, courier delivery and reconcile job; `auth_events`; Kratos UI pages; account, setup and doctor screens with emails and derived usernames; the setup claim, getting-started checklist and emergency command (§3.8); email templates; client bootstrap; deleting the local login and `accounts.password`; Alembic `0020`–`0024`. | 11–15 |
| 3 | **Done on integration branch / `main`** (#233: #234–#240; backups #121 tracked separately). Prod infrastructure: secrets delivery (#234), Caddy route allowlists and rate limits (#235, #239), prod compose and Ansible for Ory (the `ory_admin` network, separate DB roles, no `--dev`, no Mailpit) and `api`'s `OIDC_*` settings (§5.1, #237–#238, #240), and `uvicorn` trusting Caddy's forwarded client IP (#236). Awaits production apply and cutover. | 7–11 |
| 4 | **Done on integration branch** (#252: #253–#255, #268). CI contract job, Playwright, cutover/upgrade runbooks and comms, and the `ory_migrate_upgrade` Deployment workflow input. | 4–6 |
| **Core total** | | **27–39** |
| SSO-1 | **Done on integration branch** (#257: #258, #261–#264, #273). OIDC providers in Kratos OSS: institutions registry and admin UI, discovery and picker, linking from settings, `sso_required` check, readiness UI, Caddy callback paths, mock IdP in CI, onboarding runbook. | 5–8 |

**Main risks**
1. **VM replacement and data loss** when secrets are added (§8.3). Highest severity.
2. **OSS security-patch lag** across Kratos and Hydra, for a health system. Accepted (D1); reduced by a narrow public surface and advisory watching (§8.5).
3. **Kratos and the app DB drifting apart.** Mitigated by the order of operations (§3.4), reconciliation, and `sv` failing closed.
4. **Account takeover through recovery or setup codes:** guessed recovery codes, bounded by §3.7's limits (verified), and setup codes emailed to wrong addresses, because nothing is verified (§3.2).
5. **Everyone starts over at cutover:** admins recreate accounts, doctors are re-invited, and staff learn to sign in with an email. Plan the comms and the admins' time.
6. **Ory availability becomes login availability.** Existing app sessions keep working while Kratos or Hydra is down, and `api` starts without them (§2.6). New logins, and admin actions that write to Kratos, wait.
7. **No per-account login lockout** in Kratos OSS; per-IP limits only (§3.7). And whoever saturates the global recovery cap blocks recovery and setup codes for everyone while they keep it up.
8. **Memory on a 2 GB VM** that already runs LiveKit, now with two more Go services [inferred].
9. **i18n** of Kratos UI messages and recovery mail for Sinhala and Tamil.

---

## 7. Cutover

**Hard cutover (decided 2026-11-25).** No accounts, passwords or sessions carry over, and nothing is imported into Kratos. There is no dual-write, no auth flag and no fallback to the old login: the release that switches to Ory deletes it.

**Runbooks (#255):** [the cutover](runbooks/ory-cutover.md), with its checks and rollback, and [what people are told](runbooks/ory-cutover-comms.md).

### 7.1 Starting up

- **Production must be empty at cutover, and the runbook checks it.** It is pre-launch today (#121), but cutover is weeks away. If real rows exist by then:
  - the first-run wizard won't run on an initialized system, and `accounts_one_sysadmin_idx` allows only one sys-admin;
  - the `NO ACTION` foreign keys in §7.3 stop old accounts that created clinical rows from being deleted.
  - So decide before the window: either the data is disposable and the runbook resets the database to a fresh schema, or the hard cutover, decided for an empty system, needs revisiting.
- **Old app cookies can't come back.** Recreated accounts start at a random `session_version` (Phase 1), so a token minted before cutover can't match a new account with the same derived username. Rotating `JWT_SECRET` at cutover would also end them, once §8.3 makes rotating a secret safe.
- First-run setup (§3.8) names the sys-admin, who signs in through Kratos. Fresh installs use the same procedure.
- Accounts are recreated through the normal flows: the sys-admin creates admins, admins create health workers, and doctors are invited again.

### 7.2 Building and releasing it

- **Phase 1 ships to production on its own.** It doesn't touch Ory.
- **Phase 2 lands on an integration branch** (`feature/issue-218-ory-auth`), with one PR per issue targeting it. CI runs the same checks on PRs into it as on PRs into `main`. It merges to `main` once the Phase 3 work that targets `main` is live (#243, #245) and the Phase 4 runbook is ready: the merge itself ships nothing, but every deploy after it is the cutover. The rest of Phase 3 is on the integration branch (#237–#240), and `deploy.yml` applies only from `main`, so it goes live with the cutover deploy ([runbook](runbooks/ory-cutover.md) §1.1).
  - `main` then stays deployable for hotfixes in the meantime.
  - Deploys are manual (`deploy.yml` is `workflow_dispatch`), so nothing ships by accident either way.
- **Cutover day:**
  1. #243 and #245 are live. §3.7's throttling and the rest of Phase 3 go live with the cutover deploy and are checked right after it ([runbook](runbooks/ory-cutover.md) §2.5).
  2. Deploy in a maintenance window.
  3. Claim the system with the setup token (§3.8). The sys-admin signs in through Kratos and works through the getting-started checklist.
  4. Admins recreate accounts. Users were told beforehand that they'll get a new account and sign in with an email.

### 7.3 `username` stays the key

These foreign keys reference `accounts.username` [code]:

| Column | Defined at | On delete |
|---|---|---|
| `doctor.username` (UNIQUE) | `models.py:58-60`, `0001_initial_schema.py:47-48` | CASCADE |
| `doctor.approved_by`, `doctor.rejected_by` | `models.py:98-103`, `0014` | SET NULL |
| `doctor_availability.created_by` | `models.py:209-211`, `0002` | NO ACTION (blocks the delete) |
| `appointment_attachments.uploaded_by` | `models.py:273-275`, `0005` | NO ACTION (blocks the delete) |
| `queue_entries.created_by` | `models.py:330-332`, `0003` | NO ACTION (blocks the delete) |
| `capture_sessions.created_by` | `models.py:438-440`, `0015` | NO ACTION (blocks the delete) |

`username` is also used without a foreign key in `preconsult.py:193` (the LiveKit identity), `services/capture.py:103`, and the ownership checks in §4, row 10.

Switching to UUIDs or emails would rewrite 7 columns on clinical tables and about 25 comparison sites, for no gain.

### 7.4 Rollback

- **Restore all three databases** from the pre-cutover backups: the app DB, and `kratos` and `hydra` (empty then, so dropping and recreating them also works). Restoring only the app DB leaves identities in Kratos, and a second cutover attempt fails with `email_taken`.
- **Then put `main` back on the previous release:** revert the cutover's merge and image pin, and deploy from `main`. Redeploying the previous image alone (the `image_tag` input of `.github/workflows/deploy.yml`) isn't enough after the merge: the new playbook still runs Ory's jobs, and the old image lacks their scripts. A retry first reverts that revert ([runbook](runbooks/ory-cutover.md) §3).
- **Restore before redeploying.** The previous image's entrypoint runs `alembic upgrade head`, so it only starts on a database at a revision it knows. This holds for every release with a migration, Phase 1's `0019` included. `alembic downgrade` is no way back past `0024_drop_account_password`, which drops the old password hashes.
- Anything created after cutover is lost, so decide within the maintenance window.

---

## 8. Operations

### 8.1 Containers

As in `docker-compose.yml`, with exact tags pinned:
- **`ory-db-init`:** creates the `kratos` and `hydra` databases if missing.
- **`kratos-migrate` and `hydra-migrate`:** `migrate sql --read-from-env --yes`. Dev runs them on every `up`. Prod never does (#237): they're in a `setup` profile with `db-init` and `hydra-client`, which only the playbook runs; it stops the deploy if `hydra-client` fails. It reads `migrate sql status` and migrates a fresh database itself, but stops before an upgrade's migrations (some applied, more pending) until the operator has backed up and reruns it with `-e ory_migrate_upgrade=true`.
- **`kratos`:** `serve --watch-courier`. **`hydra`:** `serve all`. Both have health checks on `/health/ready`.
- **Mailpit** in dev and CI only.
- **Prod differs from dev:**
  - no `--dev` flag; Ory's production guide says not to run it;
  - no published admin ports; admin listeners bound to the `ory_admin` network, which Caddy, the frontend and LiveKit don't join (§2.7, verified in Phase 0); health checks on the public port;
  - no Mailpit; it shows every recovery code;
  - `api` doesn't depend on them (§2.6); a one-shot `hydra-client` job registers the OIDC client.

### 8.2 Database

- **Separate `kratos` and `hydra` databases** in the app's Postgres 16.
  - Dev uses the app's role.
  - **Prod gives each its own role, and the app's role stops being a superuser.** With one shared role, an SQL injection in the app would reach the Kratos password hashes. Today prod's `DATABASE_URL` uses `POSTGRES_USER` (`deployment/locals.tf:12`), which the postgres image makes a superuser, and a superuser reads every database. So Phase 3 also gives the app a non-superuser role that owns only the app database, and leaves the superuser to maintenance and backups.
  - **Done (#238):** `DATABASE_URL` connects as `haputele_app` (`app_db_user`), a login role that isn't a superuser. On every deploy, before `up`, `init-databases.sh` gives it the app database, the `public` schema and every object in it except extensions' (the superuser created them all through the app's migrations), and revokes `CONNECT` from `PUBLIC` on all three databases. So the app can't connect to `kratos` or `hydra`, and their roles can't connect to the app's. Rehearsed on a database migrated by the superuser and on a fresh one, where the app's migrations create `pg_trgm` (a trusted extension) themselves.
  - `sslmode=disable` is acceptable only because Postgres and the Ory services share one host and compose network.
- **Prod database creation:** the data directory already exists, so `docker-entrypoint-initdb.d` won't run. **Done (#237):** the playbook runs the one-shot `db-init` (`deployment/ansible/files/init-databases.sh`) on every deploy. It creates the `kratos` and `hydra` roles (login, not superuser) and their databases if missing, sets their passwords from `.env` again, and revokes `CONNECT` from `PUBLIC` on both.

### 8.3 Secrets: fix this first

- **What's needed:**
  - Kratos `secrets.cookie`, `secrets.cipher` (exactly 32 characters) and `secrets.default`;
  - Hydra `secrets.system`;
  - the OIDC client secret (shared by `api` and the bootstrap script);
  - the Kratos webhook and courier secret;
  - database passwords;
  - the Resend SMTP URI only if Kratos sends over SMTP instead (§3.5; [docs](https://www.ory.com/docs/kratos/guides/production)).
- **The problem:**
  - Every secret flows `locals.tf` → `vault.tf` → `user_data`, and `deployment/vm.tf` notes that changing a secret **replaces the VM (ForceNew)**.
  - Postgres lives on that VM's local disk, and `main` has **no backups** (issue #121; the nightly backup is unmerged on `origin/feat/nightly-database-backup`).
- **What to do first:**
  - merge the backups;
  - deliver new secrets through Ansible, and/or add `lifecycle { ignore_changes = [user_data] }`;
  - render `kratos.yml` and `hydra.yml` from Ansible templates (mode 0600), like `env.j2`.
- **Status (Phase 3):**
  - **Secrets delivery:** #234 makes the playbook read the vault from Terraform's `vault_ciphertext` output, and `vm.tf` ignores changes to `user_data`, so adding or rotating a secret no longer replaces the VM. It has to be applied before any of #237's secrets.
  - **Backups:** deferred (decided 2026-12-10). A separate backup effort replaces the unmerged nightly backup; Phase 3 doesn't depend on it.
- **Files the playbook must also ship:** **done (#237).** It renders `kratos.yml` and `hydra.yml` (mode 0600, owned by the uid each image runs as) and copies `identity.schema.json`, `courier.jsonnet` and `init-databases.sh`; the secrets are `random_password`s in `random.tf`, through `locals.tf`'s vault. A checksum of each service's config files is a label on its container, so `up` recreates Kratos or Hydra when its config changes; it wouldn't notice a mounted file.

### 8.4 Backups

- Dump the app DB, then `kratos`, then `hydra`, and restore them together. An Ory upgrade's rollback is the exception: it restores `kratos` and `hydra` only, keeps the app's clinical data, and resets the accounts that changed since ([runbook](runbooks/ory-upgrade.md) §7).
- **A dump is only useful with the secrets it was made under.** Hydra encrypts its signing keys and client secrets with `secrets.system`, and Kratos encrypts with `secrets.cipher`. Keep the secrets in the vault for as long as the dumps, and rotate them only the documented way, keeping the old secret as a fallback.
- Restore-test on a scratch VM before cutover and after every Ory upgrade.

### 8.5 Upgrades, footprint and rate limiting

- **Versions** are calendar-based `YY.Q.N` ([docs](https://www.ory.com/docs/oss/upgrading)). Kratos, Hydra, Keto and Elements are Apache-2.0.
- **Patch cadence:** OSS ships twice a year from 2027, with fixes only at the next release unless you buy the Continuous Security License ([docs](https://www.ory.com/docs/oss/commitment)). We run OSS only (D1), so:
  - **Expose only the paths the browser uses.** Caddy proxies an allowlist and returns 404 for everything else, so an unpatched bug in an unused endpoint isn't reachable. The list below carried the whole smoke test and the recovery spike in Phase 0, and `ory/spikes/subpath/probe.py` checks that 25 other paths and 17 path tricks get a 404 or 400 [verified-live]. Playwright keeps it honest. Production's Caddyfile is `deployment/ansible/templates/Caddyfile.j2` (#239); Phase 0's was `ory/spikes/subpath/Caddyfile`.
    - Kratos, exact paths: `/self-service/login/browser`, `/self-service/login/flows`, `/self-service/login`, `/self-service/recovery/browser`, `/self-service/recovery/flows`, `/self-service/recovery`, `/self-service/settings/browser`, `/self-service/settings/flows`, `/self-service/settings`, `/self-service/errors`; later `/self-service/methods/oidc/callback/…` for SSO.
    - Hydra, exact paths: `/oauth2/auth` and `/oauth2/sessions/logout`.
    - Sign-in (#221) uses nothing else: `/login` reads login flows, sign-out goes through Hydra or `api`, and nothing in the browser calls `whoami` or Kratos's logout.
    - Writes to them must come from the app's own pages (§2.5).
    - **Not public** (404 verified): registration, verification, every `/api` flow, `/sessions/whoami`, Kratos's own logout, Hydra's token, JWKS, discovery, userinfo, revocation and dynamic registration. `api` reaches what it needs over the internal network.
    - **Shared computers (#220):** Kratos won't start a recovery while any Kratos session is alive in the browser [verified-live]. `/recovery` starts its flow by fetch on the allowlisted `/self-service/recovery/browser`, so a live session comes back as 400 `session_already_available` instead of a redirect, and the page offers to sign it out. `api` does that (`POST /api/auth/kratos/sign-out`): it looks the cookie's session up with `whoami` on the internal network and deletes that one session through the admin API [verified-live]. The list above stays as it is; the browser never calls `whoami` or Kratos's logout.
  - **Watch for advisories.** Someone named watches releases and security advisories on `ory/kratos` and `ory/hydra`, and runs the upgrade runbook when a release lands.
  - **Revisit D1** if an advisory for an exposed endpoint has no OSS fix, or an institution's contract requires patch timelines. Buying the licence or moving to Ory Network (§8.6) keeps the BFF design [inferred].
- **Upgrade runbook:** back up, pull, migrate, restart. Rehearse on a restored dump, since there's no staging environment. The steps are in [`runbooks/ory-upgrade.md`](runbooks/ory-upgrade.md) (#255).
- **VM size:** `small_3_1` is probably 2 GB RAM [inferred]. Expect tens to low hundreds of MB per Ory service. Don't switch to argon2, which uses 128 MB per hash by default.
- **Rate limiting:** none in self-hosted Kratos; see §3.7 for the required design.

### 8.6 Ory Network (rejected, D1)

Recorded for when D1 is revisited (§8.5); not planned.

- **Price:** Production plan $770/year with a $21/month credit, then $0.14 per daily active user per month ([pricing](https://www.ory.com/pricing)).
- **What you get:** managed patching, a custom domain, PII region choice and managed rate limiting [inferred].
- **Fit:** the BFF design works unchanged against hosted OAuth2 endpoints [inferred]. It saves about 3–5 person-days of infrastructure work.
- **Also needed:** custom SMTP for custom templates, and a review of cross-border transfer under Sri Lanka's PDPA. Only staff emails would leave; no patient data goes to Ory.

### 8.7 Audit trail

After cutover, failed logins never reach the app: Kratos handles them. So the record is split, and each half needs a retention.
- **The app** writes an `auth_events` row (Phase 2, Alembic `0022`, #222) for: sign-in through the callback (with `amr`), refusals at the gate, sign-out, every `sv++` with its reason and actor, resets, disable and enable, deletes, setup codes (issued, and used per the webhook or reconcile), and first-run setup: the claim, re-issues, its completion and the emergency command (§3.8). Retention: a year (decided 2026-12-09, #240).
  - **Built in #222:** the table and `services/auth_events.record` (each row has `event`, `username`, `kratos_identity_id`, `actor`, `reason`, `detail`, and the request's IP and request id); no foreign key, so the trail outlives the account. Written today for every `sv++`, the Kratos events, resets, setup codes issued and used, disable and enable, deletes, doctor rejection, deactivation, reactivation and purge, each reconcile change, and a browser ending the Kratos session it holds (`POST /auth/kratos/sign-out`, recorded without whose session it was). The actor is the admin's username, or `kratos`, `reconcile`, `cli` or `browser`. Sign-in, refusals and sign-out (#221) and first-run setup (#223: `setup_claimed` and `setup_completed`, with actor `setup-token` for whoever holds the token) are recorded too.
- **Kratos** logs login failures in its JSON logs [inferred: check which fields identify the account], and **Caddy** logs every request as JSON, 429s with the client's address (#239). Caddy's logs, its access log and its own (which writes a failed request whole, an upstream being down, say), keep no request or response header: four reviews found one leaking header after another (`Referer`, Next.js's `Next-Url`, `Next-Router-State-Tree` and `Refresh`, `X-CSRF-Token`, a download's `Content-Disposition`). The access log adds back `user_agent`, `origin`, `sec_fetch_site`, `request_id` (the api's `X-Request-ID`), `retry_after` and `location`. Noncanonical paths and absolute redirect destinations are discarded in full before the query. Every query value (keys stay) and the capture and doctor-onboarding links' path tokens are `REDACTED` in the URL and in `location` (`caddy_log_redact`) [verified-live, Caddy v2.11.9 with the rate-limit module: a 308 with `Refresh`, a download, a 429 and an upstream down logged no header and none of the secrets sent, with `retry_after` on the 429 and `request_id` from the api]. Ship both to the host's journal through the compose logging driver, size-capped, for about 90 days.
- **Done (#240):**
  - `auth_events` keeps a row for `AUTH_EVENTS_RETENTION_DAYS` (365; 0 keeps all). Each pass of the `identity-reconcile` loop deletes older rows through `auth_events.prune`, which uses the `occurred_at` index. It runs whether or not Kratos answers, and a failed prune doesn't stop the pass.
  - Every production container logs to the host's journal (compose's `journald` driver, tagged with the container's name). The playbook's `/etc/systemd/journald.conf.d/60-haputele.conf` keeps it on disk for 90 days, capped at 2 GB.
- **Not covered:** a per-account history of failed logins inside the app. Add it only if an incident calls for it.

---

## 9. Institutional SSO

### 9.1 Facts

- **Kratos OIDC providers are static config entries** under `selfservice.methods.oidc.config.providers[]`.
  - Fields include `id`, `provider` (`generic`, `microsoft` with `microsoft_tenant`, `google`, …), `issuer_url`, `client_id`/`client_secret`, `mapper_url`, `claims_source` and `pkce` [src].
  - The callback is `<public base_url>/self-service/methods/oidc/callback/<provider-id>`.
  - A provider added to `kratos.yml` takes effect without a restart: Kratos watches its config, and a new `kratos.yml` renamed into place, as Ansible writes it, was offered by the next login flow within seconds [verified-live, SSO-1a]. Production recreates Kratos on any config change anyway (its checksum label, #237).
- **Organizations don't work in OSS.** `organization_id` on a provider and automatic account linking by email (`account_linking_mode: automatic`) are "only effective in the Ory Network" [src]. Organizations need Ory Network or the OEL ([docs](https://www.ory.com/docs/kratos/organizations), [OEL](https://www.ory.com/docs/oel/getting-started)).
- **Kratos OSS has no SAML.** Its `saml` package contains only API model types [src].

### 9.2 Scope: OIDC only

SSO uses Kratos OSS's OIDC providers. **SAML is not supported** (D15).
- An institution whose identity provider speaks only SAML can't use SSO. Its staff sign in with email and password like everyone else.
- Entra ID, Google Workspace, Okta and AD FS all offer OIDC [inferred]. Academic federations such as eduGAIN are SAML-based, so institutions that only federate that way are out.
- Ruled out with SAML: Ory Polis as a SAML bridge, the Ory Enterprise License, and Ory Network organizations.
- **Onboarding an institution:** register an app in its IdP, add a provider entry and its secret (deployed into `kratos.yml`), deploy, and add an app `institutions` row. Runbook: [`docs/runbooks/ory-sso-onboarding.md`](runbooks/ory-sso-onboarding.md).
- **One provider per institution (D20).** Its issuer is the institution's own tenant: for Entra, `microsoft` with `microsoft_tenant: <tenant id>`, not `organizations` or `common`. A multi-tenant provider would accept anyone with an account at any tenant, and `amr` can't tell them apart (§9.3). Google has no per-tenant issuer, so a personal Google account could be linked to a Workspace institution's provider; `sso_required` means less there unless the Workspace domain (the `hd` claim) is checked, which isn't verified for Kratos OSS.
- **Cost:** no licence and no extra containers. Effort 5–8 person-days (SSO-1).

### 9.3 Linking and provisioning

- **With registration disabled, an unlinked SSO login fails.** Kratos sends the browser back to the login page, its flow now carrying message 4000001, "Registration is not allowed because it was disabled", and creates nothing [verified-live, SSO-1a]. The login page must explain: "Your institution account isn't linked yet. Sign in with your email and password, then link it under Account security, or ask your administrator."
- **Ways to link:**
  - **(recommended, D17)** the user links from the settings flow, which needs a privileged session;
  - an admin pre-sets `credentials.oidc.config.providers[{provider, subject}]`, which works only when the subject is predictable (for Entra, use `oid`). The admin API accepts it and the subject then signs in [verified-live, SSO-1a];
  - automatic linking by email is **not available in OSS** (§9.1).
- **No just-in-time provisioning.** It would create new identities instead of linking the admin-created ones, and bypass the profile and approval flow.
- **Passwords:** keep one as break-glass by default. Per-institution SSO-only accounts are D16.
- **Enforcement:** the ID token's `amr` is `["oidc"]` after an SSO sign-in and `["password"]` after a password one [verified-live, SSO-1a]. Neither the ID token nor Hydra's consent request says which provider signed in [verified-live]. And Kratos's settings flow will link any configured provider, not only the account's institution's. So for an account whose institution has `sso_required`, the callback lets the sign-in through only when:
  - `amr` includes `oidc`;
  - the identity holds at least one link, and every link it holds (`credentials.oidc` identifiers, `<provider>:<subject>`) is to one of the institution's `kratos_provider_ids`;
  - and every link is one the app has accepted for the account (`accounts.sso_links`).
  - With only its own institution's providers linked, an SSO sign-in can only have come through one of them. A link to another institution's provider is refused until it's removed. `/settings` offers only the institution's providers.
- **Why accepted links:** Kratos still accepts a password sign-in for an `sso_required` identity and leaves a Kratos session, though the callback refuses it. That session is privileged for a while, so anyone with the password could link their *own* account at the same institution from the settings flow, and the provider rule alone would then let them in. So the app keeps, per account, the links it has accepted:
  - **First use:** an SSO sign-in (`amr` includes `oidc`) by an account with no accepted links, whose identity holds exactly one link, to one of its institution's providers, records that link (`sso_link_accepted` in `auth_events`). This happens whether or not `sso_required` is on, so staff who already sign in with their institution are recorded before an admin turns the requirement on.
  - **Under `sso_required`:** a link the app hasn't accepted is refused with `sso_link_unrecognised` ("Your institution sign-in has changed. Ask your administrator to reset it."). That covers a second link beside an accepted one, a replaced link, and two or more links with none accepted. Which refusal a password sign-in gets depends on the links the identity holds (below).
  - **Linking under `sso_required` (#263):** which refusal a password sign-in gets depends on the links the identity holds now, which the callback asks Kratos for every time (one call; a lookup it doesn't answer is `identity_unavailable`, failing closed). The accepted links alone can't decide: someone can unlink in Account security after their link was accepted, and the app keeps the accepted one, so `sso_required` would send them to an institution sign-in Kratos refuses (4000001) with no way to `/settings`, locked out until a reset.
    - **none:** `sso_link_needed`. The account (never linked, reset, moved, or unlinked since) can't sign in until it links, and linking needs a privileged Kratos session, which its refused password sign-in never brought to `/settings`. But `sso_required` (whose page says to ask an administrator) if Kratos offers none of the institution's providers, so there's nothing to link with; if Kratos won't say which it offers, `sso_link_needed`, and Account security says nothing can be linked if so.
    - **exactly one, to one of the institution's providers, accepted or able to be on first use (nothing accepted yet):** `sso_required`. Signing in with the institution goes through, accepting it if it's the first.
    - **anything else** (another institution account linked after an unlink, another provider's, or two or more): `sso_link_unrecognised`, for an admin, as a link the app hasn't accepted is.

    Like the other refusals, `sso_link_needed` ends this sign-in: Hydra's login session by `sid`, which also ends the Kratos session it was accepted with, because `urls.identity_provider` is set [verified-live on v26.2.0, #263]. A shared clinic computer keeps nothing: the next person at `/login` gets a form, not the last person's sign-in. `/login` says "Link your <name> account to continue"; **Link your account** starts a plain Kratos browser login (no `login_challenge`, the same kind of flow Account security's refresh uses) that comes back to `/settings?link=<slug>&next=<page>`, explained as "Enter your password to link <name>." and offering only the password. `/settings` then starts the link at once, on to the institution's sign-in page and back; "Continue with <name>" ends the Kratos session and opens `/login` (with `next`) with the institution offered, so the sign-in is a new one through the institution (Hydra asks Kratos, which has no session and shows the form), accepting the link on first use. **The person types their password twice on this path**: once for the sign-in the callback refuses, and once for the Kratos sign-in that links. Only the first sign-in's Kratos session could carry over, and keeping it behind a refusal leaves a shared computer signed in for whoever sits down next; nothing else can make a new one, since only Kratos's own login flow takes a password (D28: the backend never handles it). An account still holding its accepted link gets `sso_required`, and its Hydra and Kratos sessions end, as before. In link mode, `/login` starts over (a flow it can't use, or a Kratos session that appeared meanwhile) with another sign-in to link, not a Hydra sign-in that would be refused again. Account security, reached to link or for an institution that requires its sign-in, says "Your <name> account can't be linked right now. Ask your administrator." when Kratos offers none of its providers.
  - **The remaining risk:** first use trusts whoever links first. Someone with the password who links their own account before the owner ever signs in with their institution is accepted. That holds under `sso_required` too, for any account with no accepted link: `sso_link_needed` offers its password holder the link (after the password again), and whoever links and signs in first is accepted. It adds no power (the password always got a privileged Kratos session through Kratos's own login flow, and with it a link, as #262's bypass check showed); it makes linking easy for the owner. So link staff, and have them sign in with the institution once, before turning the requirement on; and after a reset because a link wasn't the person's, reset their password before they link again. The runbook says so.
  - **Reset:** whoever manages the account (and the sys-admin or an admin for a doctor, from the doctor's page) can "Reset institution sign-in". It ends the account's sessions first (`session_version`, committed, as a password reset does), then removes the identity's links in Kratos (`DELETE /admin/identities/{id}/credentials/oidc?identifier=<provider>:<subject>`, one call per link [verified-live on v26.2.0]), ends its Kratos and Hydra sessions, and forgets the accepted ones, recorded as `sso_links_reset`. The sessions end because one may have come through the link being removed. Kratos not answering is a 503 with the person already signed out of the app; retrying finishes it. The next link the person makes is accepted on first use: they link from Account security, reaching it through `sso_link_needed` where the requirement is on. If the link wasn't theirs, reset their password too: someone else had it.
  - **The person's own unlink** (#263): Account security offers "Unlink <name>" only where the institution doesn't require its sign-in. That's the page, not a rule Kratos enforces: its settings flow knows nothing of `sso_required`, so someone with the password could still unlink through Kratos directly, which only stops the owner signing in with the institution until a reset (it signs nobody in). An unlink leaves the accepted link in the app: once the requirement is on, a password sign-in is sent to link (`sso_link_needed`, above), linking the same institution account again matches it, and a different one isn't accepted, so it is `sso_link_unrecognised` until a reset.
  - **Changing an account's institution** (set, move or clear; accounts and doctors) resets its links the same way, without the sign-out: the old institution's links mean nothing at the new one, and an accepted link kept would stop the new one ever being accepted. Kratos's links go first, so if Kratos doesn't answer the whole change fails (503) and nothing is changed; the app holds no link Kratos no longer has, and Kratos none the app has stopped expecting. Rejecting a doctor forgets the accepted links (the identity, links and all, is deleted). Moving an account into an institution that requires its own sign-in, from one that doesn't (or none), also ends its sessions, as turning the requirement on does.
- **A refusal ends only this sign-in.** For `sso_required`, `sso_link_needed`, `sso_link_unrecognised` and a links lookup Kratos doesn't answer (`identity_unavailable`), the callback ends Hydra's login session named by the ID token's `sid` (`DELETE /admin/oauth2/auth/sessions/login?sid=`) and this browser's Kratos session, not every session the identity has. Otherwise anyone with the password could sign the real person out everywhere. The gate's refusals (pending, rejected, disabled, no account) still end every session.
- **Turning the requirement on** bumps `session_version` for every account at the institution (never the sys-admin), so password sessions minted before it end, and everyone signs in again with the institution. The Institutions form says so before saving.
- **Roles stay in the app.** Institutional IdP claims, such as Entra groups, are never trusted for HapuTele authorization.

### 9.4 Plan changes for SSO

- **Identity schema:** unchanged.
- **App DB:** a new `institutions` table (`id, name, slug, email_domains, kratos_provider_ids, sso_required`) and `accounts.institution_id`, in the next Alembic revision (`0025` as of SSO-1).
- **Done (#261): the registry.**
  - Alembic `0025_institutions`: the table (name unique ignoring case, a url-safe unique slug, lowercased domains, `sso_required` only with a provider) and `accounts.institution_id`, `ON DELETE RESTRICT`. The downgrade drops both.
  - `services/institutions.py` holds the rules: an email domain, and a provider ID (D20), each belong to one institution at most, checked under an advisory lock since arrays can't carry a unique index; domains are validated as the part after an email's `@`; provider IDs follow the deployment template's rule (`^[a-z0-9]+(-[a-z0-9]+)*$`, #264); an account write locks the institution it names (`FOR KEY SHARE`), so the institution can't be deleted under it; deleting an institution accounts belong to is 409 `institution_in_use`. Changes are recorded in `auth_events` (`institution_created`, `_updated`, `_deleted`, and `account_institution_changed`), since they decide how accounts sign in.
  - `/institutions`: the sys-admin creates, edits and deletes; admins and the sys-admin list. Each provider ID carries a `status`: `configured` if a new API login flow (`GET /self-service/login/api` on Kratos's public API) lists it as an `oidc` node [verified-live on v26.2.0], `not_configured` if not, `unknown` if Kratos doesn't answer. The reading is cached for 30 seconds (5 after a failure).
  - Accounts: `add_account` gives a new account the institution whose domains include its email's, exact domains only, unless the caller names one or none: operating accounts, legacy doctors and onboarded doctors alike. Whoever manages an account sets or clears it (`institutionId` on `POST`/`PATCH /accounts`, and on `PATCH /doctors/{id}` for a doctor), and the roster shows it. Changing the email doesn't change it. Rejecting a doctor clears theirs, so a tombstone never keeps an institution from being deleted. The sys-admin belongs to none (422 `institution_not_for_sysadmin`): its password is the way back in, so `sso_required` must never reach it.
  - UI: a sys-admin Institutions screen, the institution on the account forms and roster, and "Connect institutions (optional)" on the getting-started checklist.
- **Discovery:**
  - `GET /auth/sso/discover?domain=` (the email's domain only);
  - `/login` shows "Continue with <institution>", which submits `method=oidc`, `provider=<id>` and `upstream_parameters.login_hint`;
  - a searchable picker as fallback.
  - Kratos OSS `identifier_first` is experimental, and domain routing is Network/OEL only.
- **Done (#262): sign-in.**
  - `GET /auth/sso/discover?domain=` (no session) answers `{institution: {name, slug}, providerId}` for the institution whose email domains include that exact domain and that has a provider Kratos lists, its first such provider; otherwise `{institution: null}`. The page sends only the part after the email's last `@`, lowercased, so no address reaches the access logs. It never looks at accounts, so it says nothing about whether one exists. A malformed domain is 422 `domain_invalid`; the answer is `no-store`. `GET /auth/sso/institutions` lists `{name, slug, providerId}` for the picker, institutions without a configured provider left out. Both answer as if there were no institutions when Kratos doesn't.
  - `/login`: once the typed email settles (on blur, or half a second after typing stops), "Continue with <institution>" posts the login flow with `method=oidc`, the provider and `upstream_parameters.login_hint`, through the same SDK call as the password form, so Kratos's 422 redirect is followed. Kratos's own provider buttons aren't shown, and nothing is offered unless the flow lists the provider. "Sign in with your institution" opens the searchable picker (no `login_hint`). The password form stays (D16).
  - An unlinked SSO login (4000001 with Kratos's "Registration is not allowed" text; other 4000001 reasons, such as a cancelled IdP sign-in, show Kratos's text) shows §9.3's message.
  - The callback checks §9.3's rule after `post_login_gate`, for an account whose institution has `sso_required`, never the sys-admin's. The links come from Kratos's admin `GET /admin/identities/{id}`: its `oidc` credential's identifiers are there without `include_credential=oidc`, which would also return the upstream tokens Kratos stored [verified-live on v26.2.0]. A refusal is `/login?error=sso_required&institution=<slug>`, recorded in `auth_events` like the others; Kratos not answering is `identity_unavailable` (fail closed). The refusal page names the institution, and its "Sign in again" offers that institution's button before an email is typed.
  - Review fixes: accepted links (Alembic `0026_account_sso_links`: `accounts.sso_links text[]`, default empty) with first-use acceptance and `sso_link_unrecognised`; `POST /accounts/{username}/reset-institution-sign-in` and `POST /doctors/{id}/reset-institution-sign-in` (answer `{removedProviders}`) behind "Reset institution sign-in" on the account panel and the doctor's page; these refusals end only this sign-in; turning `sso_required` on signs the institution's accounts out; `/login` submits the flow one way at a time (the password form and an institution's button share one pending state, and a second submission is ignored). Second review: the reset also signs the person out everywhere; changing an account's institution resets its links, and moving it into a requiring institution signs it out (the forms say so before saving); the institution an "SSO required" refusal remembers is read once per login page, so a wrong password doesn't lose it.
  - Verified live against the mock IdP (`docker-compose.sso.yml`): discovery, an unlinked login's message, linking from the settings flow then SSO into the app (`amr` `["oidc"]`), and with `sso_required` a password sign-in refused while SSO still signs in.
- **Done (#263): linking from Account security.**
  - `GET /auth/kratos/institution` answers `{institution: {name, slug, providerIds, ssoRequired} | null}` for the account whose Kratos session the browser holds. `/settings` can be reached with only a Kratos session (after a setup code, or `sso_link_needed`), so it can't ask `/auth/me`. The caller is who Kratos's `whoami` says the `ory_kratos_session` cookie belongs to: nothing in the request names an account, so it can't be asked about anyone else's, and an app session without a Kratos one is 401 `no_kratos_session`. `null` for no account, no institution, or the sys-admin. Guarded like `/auth/kratos/sign-out` (only from our own pages), `no-store`, and Kratos not answering is 503. The page asks only once the settings flow offers any `oidc` node, so a deployment without providers asks nothing new.
  - `/settings` lists the flow's `oidc` `link`/`unlink` nodes for the institution's providers only (Kratos offers every provider it has), under the institution's name: "Link <name>", or "Unlink <name>" while the institution doesn't require its sign-in. They post the flow with `method=oidc` through the same SDK call as the password, so a link follows Kratos's 422 redirect to the IdP and an expired privileged session goes to the existing refresh handling; one submission at a time. The SDK sends no `csrf_token` for this method, and Kratos goes by the session cookie [verified-live on v26.2.0]. A link or unlink succeeds with the same message 1050001 a password gets; a link's return is marked `active: "oidc"`, an unlink's answer isn't [verified-live on v26.2.0]. So the page goes by what it submitted, kept in `sessionStorage` under the flow's id when it leaves for the IdP or for Kratos's refresh login (after which Kratos finishes the link or unlink itself [verified-live]), else by `active`; it says "<name> linked." or "<name> unlinked." from what it submitted (from which way the nodes now point only when it kept nothing), and shows none of the password copy; after an unlink the URL names Kratos's next flow, so a reload shows the form rather than "Password saved". With no app session, "Continue with <name>" ends the Kratos session, remembers the institution, and opens `/login` (with the `next` it came with), which offers it before an email is typed. A 401 `no_kratos_session` from the institution lookup (the Kratos session ended meanwhile) shows the signed-out page.
  - The callback: `sso_required` and a password sign-in go by the links the identity holds now (§9.3): none is `sso_link_needed` (`sso_required` if Kratos offers none of the institution's providers), one of the institution's that is accepted or can be on first use is `sso_required`, anything else `sso_link_unrecognised`. So a person who unlinked in Account security before the requirement came on is sent to link, not locked out. A login submitted after a Kratos session appeared under the form (another tab) comes back as the flow with 4000001 "A valid session was detected…", not as `session_already_available` [verified-live on v26.2.0]; `/login` starts over on either, as a sign-in to link in link mode. `sso_link_needed` ends this sign-in like the others. `/login` says "Link your <name> account to continue"; its button starts Kratos's plain sign-in back to `/settings?link=…`, which `/login` renders as "Enter your password to link <name>." without the institution buttons, and `/settings` then starts the link. Everything else about `sso_required` is as before.
  - Verified live in Chromium against the mock IdP: linking from Account security, signing in with the institution (the link accepted), unlinking, a link and an unlink after the privileged window ("Confirm it's you", then Kratos finishes it), and with `sso_required` on and the account reset, a password sign-in to "Link your Dev Clinic account to continue" with this browser's sessions ended, the password again, the link, and "Continue with Dev Clinic" into the app at `next` with the link accepted.
- **Done (#273): who has linked.**
  - `institutions.link_state` is §9.3's rule for the links an identity holds now against the accepted ones: none is `not_linked`; exactly one, to one of the institution's providers, accepted or acceptable on first use, is `linked`; anything else is `needs_reset`. The callback refuses by it (no change in what it lets through), and the screens show it, so they can't disagree.
  - `GET /accounts/{username}/institution-sign-in` and `GET /doctors/{id}/institution-sign-in` answer `{state}`: one of those three, `not_set_up` for an account with no identity yet (it hasn't used a setup code, so there's nothing to link from), `unknown` if Kratos doesn't answer, or `null` for no institution. For whoever manages the account (as its reset). One `GET /admin/identities/{id}` each, so they're asked apart from the roster and the doctor's detail, which never wait on Kratos. The account panel, the doctor panel and the doctor's page show "Linked", "Not linked yet", "Needs a reset", "Not set up yet" or "Couldn't check" above "Reset institution sign-in". "Couldn't check" (with "Check again") is only for Kratos or the network failing; a 403 or 404 shows the error.
  - `GET /institutions/{id}/readiness` (sys-admin) counts the institution's accounts by state: `{people, checked, linked, notLinked, needsReset, unknown, notCounted, partial}`. `people` are those who can sign in; `notCounted` the rest (disabled, a doctor deactivated or rejected, or not set up yet), who can't sign in either way, so they never stop it from saying everyone's ready. A doctor awaiting approval is counted. It reads Kratos's admin list filtered by `ids` (up to 500 per request) with the same `include_credential=code` as reconcile (§5, #277): every type's identifiers, the oidc ones included, and no secret (`oidc` would return the upstream tokens) [verified-live on v26.2.0]. A hundred identities a request, at most 1000 people (the first by username); a request Kratos doesn't answer makes its hundred `unknown`, and the others keep their state; `partial` when not everyone was checked or known. The Institutions form asks only when "Require sign-in with the institution" is ticked, and says, for example, "12 of 15 linked. 3 will need to link before they can sign in." A reset, or moving someone in or out of the institution, asks again.
  - The onboarding runbook's pre-requirement check uses these screens instead of the admin API.
- **Institution callbacks through Caddy (#264, #251).** Ansible adds one exact `/.ory/kratos/public/self-service/methods/oidc/callback/<id>` path per configured Kratos provider and none when SSO is off. The IdP returns by cross-site GET. Caddy refuses cross-site POST (`response_mode=form_post`).
- **Secrets:** per-institution OIDC client secrets in `kratos.yml` through sops. Kratos `secrets.cipher` also encrypts stored upstream tokens.
- **Tests:** a mock OIDC IdP in CI, such as `navikt/mock-oauth2-server` or a second Hydra. Cover:
  - link from settings, then SSO login, then the callback with `amr=oidc`;
  - an unlinked SSO login landing on the error page;
  - an `sso_required` institution rejecting password login.
- **Done (#264): the tests in CI.** Both jobs of `.github/workflows/e2e.yml` start the stack with `docker-compose.sso.yml` (`E2E_COMPOSE`), so Kratos offers `dev-clinic` and `navikt/mock-oauth2-server` 8.0.1 plays the institution's IdP; `E2E_SSO=1` makes the SSO tests fail rather than skip without it. The other tests are unchanged by it: their accounts belong to no institution. Each SSO test makes its own institution with `dev-clinic` and a health worker there, as the sys-admin, and deletes the institution afterwards (a provider belongs to one institution at most, D20). The audit trail and `accounts.sso_links` are read in the api container, since no API serves them. `docs/E2E.md` says how to run them locally.
  - `e2e/contract/test_sso_flow.py`, over HTTP: discovery by domain only (an address is 422 `domain_invalid`); an unlinked SSO login back on the login flow with 4000001, not an error page, and nothing created or linked; a link through the settings flow with a password session, then SSO through Hydra into the app with `amr` `["oidc"]` and one `sso_link_accepted`; `sso_required` turned on signing a password session out, a password then refused (`sso_required`, this browser's Kratos session ended) while SSO still signs in; the bypass, a password-only Kratos session unlinking the owner's link and linking another subject, refused as `sso_link_unrecognised`; and "Reset institution sign-in" removing the links and ending the sessions, a password then `sso_link_needed` with nothing left signed in, and the next link accepted afresh.
  - `e2e/browser/test_sso.py`, through the pages: "Continue with <name>" for an address at the institution's domain (discovery sent only the domain); signing in through the mock IdP's page to the role's home; "Link <name>" in Account security, back to "<name> linked."; and `sso_link_needed`: "Link your <name> account to continue", "Link your account", the password again, the link, and "Continue with <name>" to `next`.
  - Still to come for #264: Caddy's callback route (runbook step 5).

---

## 10. Decisions

**Decided**
- Adopt Kratos + Hydra, self-hosted; Keto not adopted. PR #170 (in-house doctor recovery) closed in favour of this.
- The app integrates as a confidential OIDC client and keeps its own JWT session cookie (§2).
- Kratos and Hydra get separate databases in the app's Postgres.
- **D3:** `username` stays the app's internal key.
- **Login is by email** (2026-11-23).
- **Hard cutover, with no account or data migration** (2026-11-25).
- **D24:** placeholder addresses for staff with no mailbox use `haputele.local` (2026-11-25).
- **D7, D8, D21:** every account requires an email, never verified, and it needn't be a working mailbox (2026-11-25). Self-service recovery works wherever the mailbox is real; admins can always issue a setup code, handed over in person (D28).
- **D13:** throttling recovery and login is required before cutover (§3.7). The mechanism is verified (Appendix C): per-IP limits at Caddy, and a global cap on recovery.
- **D1:** run free OSS Ory only, with no Continuous Security License or OEL (2026-12-07). The patch lag is accepted and reduced as §8.5 describes.
- **D15:** SAML is not supported; institutional SSO is OIDC only (2026-12-07, §9.2).
- **D19:** Kratos and Hydra are served on sub-paths of the app's origin. The recommendation was conditional on the Phase 0 spike, which passed (2026-12-07, §2.7).
- **D28:** authentication stays wholly in Kratos (2026-12-08). Kratos owns recovery, password changes and the password policy; the backend never handles a person's password. Admins, the setup wizard and doctor onboarding issue setup codes (§3.3). The backend's only Kratos calls are the admin actions an admin's permissions allow (#215).
- **D29:** first-run setup only names the sys-admin (2026-12-09, §3.8). The setup token never signs anyone in and stays valid until the sys-admin's first sign-in; creating accounts and roles moves to a getting-started checklist after sign-in; a server command gives emergency access to a locked-out sys-admin.

**Open** (the recommended default applies unless changed)

| ID | Question | Recommended |
|---|---|---|
| D4 | Block deactivated doctors (`Doctor.active = false`) at login and per request | Yes |
| D5 | Check pending approval in the callback only; later status changes revoke through `sv` | Yes |
| D6 | The app creates the Kratos identity during onboarding | Yes |
| D9 | App JWT capped at 8h by `auth_time`; no refresh tokens; no `prompt=none` | Yes |
| D10 | Custom UI on `@ory/client-fetch` or Ory Elements | Custom: the spike found four node kinds to render (§3.6) |
| D11 | MFA | Later |
| D14 | First-run setup keeps minting the app cookie directly | Settled by D29: setup never signs anyone in; the sys-admin signs in through Kratos like everyone else |
| D16 | Per-institution SSO-only accounts, or keep a password as break-glass | Keep a password |
| D17 | User links SSO in settings, or an admin pre-sets the subject | User links |
| D18 | Hydra consent and logout go straight to backend endpoints, or through frontend pages | Backend endpoints |
| D20 | Multi-tenant Entra/Google providers gated by the institution allowlist, or per-institution registrations | Per-institution registrations. `amr` says only `oidc` (SSO-1a), so with a multi-tenant provider a personal account, or another tenant's, could satisfy `sso_required` |
| D22 | Keep `doctor.email` as the profile and audit copy, written together with `accounts.email`, or merge it away | Keep, in lockstep; rejected doctors' tombstones need it |
| D23 | Derive new usernames from the email, or keep asking for one | Derive |
| D25 | Setup codes: lifetime, and which accounts' codes may be emailed | 24h; never emailed for admin accounts, which get theirs in person |
| D26 | Guarantee of `sv++` after a password change, given the asynchronous webhook gives up after about 3 seconds (§5.1) | Reconcile every 5 minutes against `credentials.password.updated_at`, which moves on every recovery and settings change, so a missed webhook leaves app sessions alive for at most 5 minutes; Kratos sessions are revoked by the hook itself. The alternative, checking the Kratos session on every request with a short cache, brings back a per-request Ory dependency |
| D27 | Force a password change at the next login after an admin sets one | Settled by D28: admins don't set passwords |

---

## Appendix A. Verified on the dev stack

Run `docker compose --profile ory up -d kratos hydra`, then `python3 ory/smoke.py`. It is safe to rerun. All of the following pass on v26.2.0:

- **Identifiers**
  - Email identifiers are stored lowercased, login with a different case works, and a second identity with the same email in another case gets a 409.
  - With verification disabled, identities have no verifiable addresses, and the verification flow answers "Verification is not allowed because it was disabled".
- **Login**
  - The full Hydra → Kratos → Hydra → callback flow works.
  - Consent is requested even with `skip_consent: true`, and the admin API accepts it with a custom `preferred_username` claim.
  - A static `client_id` is honoured.
  - The token exchange with scope `openid` returns an ID token and no refresh token.
  - The ID token's `sub` is the Kratos identity ID, and `iss`, `aud` and `nonce` check out.
- **Recovery**
  - Self-service recovery finds the address in any case and mails nothing for unknown addresses.
  - A correct code gets a 422 `browser_location_change_required` that redirects to the settings flow.
- **Logout:** Hydra redirects to the logout handler even with `skip_logout_consent: true`. Accepting it ends at `post_logout_redirect_uri`, and the Kratos session is revoked.
- **Setup codes:** a code on a password-less identity opens the frontend `/recovery?flow=` page. The flow has no CSRF node, and the code leads to the settings flow, where the invitee chooses a password and signs in with it.
- **Setup codes in person:** the same for a `haputele.local` placeholder address (D24), with nothing mailed.
- **Config finding:** `oauth2_provider.override_return_to` requires Hydra's public URL in `selfservice.allowed_return_urls`.

**Through the app (#221)**, with `api`, `hydra-client` and `next dev` against the same stack, driven by Playwright:
- **Sign-in:** `/login` → `/api/auth/login` → Hydra → Kratos → `/api/auth/consent` → `/api/auth/callback` → `next`, as a healthworker and as an admin; `oidc_idt` is HttpOnly at `Path=/api/auth/` and no `oidc_tx` cookie is left. An email in another case signs in.
- **Hydra's challenges are stateless in v26:** a used consent challenge answers GET 200 and accept 200 again, not 410. Accepting consent or logout returns 200 with `redirect_to`; rejecting a logout returns 204 with none.
- **Refresh:** with a Kratos session and no remembered Hydra login, Kratos's challenge flow is a refresh (hidden identifier, message 1010003, button 1010001); `/settings`'s 403 `session_refresh_required` leads to the same form with `return_to`.
- **Setup code:** redeeming one, then "Continue to sign in", asks for the new password once (the refresh form) and lands in the app. Over another person's app session, that session is ended first and the new one belongs to the code's owner.
- **Logout** goes through Hydra and the API's handler, and leaves no app session, Kratos session or `oidc_idt`.
- **A disabled identity** with the right password gets 401 "identity is disabled" from Kratos; `/login` shows it as the disabled-account message.
- **A replaced identity** (#220's reset, simulated by deleting the identity and creating another with the same email): Hydra's remembered login for the old one never reaches the callback, because Kratos has no session to accept it with and shows the form. Without revoking Hydra's sessions first, the new identity then needs two passwords (§2.3); revoking first, as the reset does, makes it one.
- **The identifier node** is `type: text` with label 1070002 and no `autocomplete`, so the form renderer adds an email keyboard and `autocomplete="username"`.

**From the security review**, on the same stack:
- **Recovery brute force:** a flow dies after 5 wrong codes, but new flows are unlimited. One client managed about 130 guesses a second, which is about 2 hours on average for a 6-digit code (§3.7).
- **No login lockout:** 60 wrong passwords in a row all got a plain 400, at about 3.6 a second.
- **A disabled identity** gets the generic 400 for a wrong password, but a 401 with no message for the right one.
- **The Kratos admin API accepts password `"a"`.**
- **Email changes:** after an admin changes the email, both the old and the newest recovery code fail.
- **Return-to checks:** `allowed_return_urls` rejects `evil.example`, `localhost:3000.evil.example`, `localhost:3000@evil.example` and `//evil.example`.
- **Hydra is locked down:** dynamic client registration is off (`/oauth2/register` returns 404), and its admin paths aren't served on the public port.
- **Hydra keeps no login sessions** for Kratos-driven logins: `hydra_oauth2_authentication_session` stays empty. *Wrong, per #221: it keeps them (§2.3).*
- **Disabling works:** once an identity is `inactive`, `whoami` returns 401, and its revoked sessions don't continue a login.
- **JSON clients** that start a login while a Kratos session exists get 400 "valid session detected".

**App-side check:** the app's `EmailStr` (`pydantic` 2.14.4, `email-validator` 2.4.0) rejects `…@haputele.invalid` and `…@haputele.local` as special-use names, and accepts an ordinary domain. Removing `local` from `email_validator.SPECIAL_USE_DOMAIN_NAMES` admits every `.local` address, not just ours.
- **Earlier finding, before verification was disabled:** admin codes left an address `pending`, while self-service recovery verified it.

## Appendix B. Bugs fixed in Phase 1 (#213)

- **`deps.py` used `jwt.ExpiredSignatureError` and `jwt.PyJWTError` without importing `jwt`.** The import was dropped in `bbe7cda`.
  - Any expired, tampered or wrong-secret cookie raised a `NameError`, so the client got a 500 instead of a 401.
  - The frontend then showed its retry screen instead of sending the user to `/login`.
- **`routers/accounts.py` `_account_is_referenced` missed `capture_sessions.created_by`.** That foreign key has no `ON DELETE`, so it blocks the delete (`0015_capture_sessions.py:44`), and deleting an account that created a capture session returned 500 instead of 409 `account_in_use`.
- **Login didn't check `Doctor.active`, and sessions couldn't be revoked.** `post_login_gate` (D4) fixed the first, and `sv` the second.

## Appendix C. Phase 0 spikes (#212)

On Kratos and Hydra v26.2.0, 2026-12-07 and 2026-12-08 (after the review of #214). The spikes run as their own compose project with their own volumes, so the dev stack's data is untouched. They publish the same host ports, so stop the dev stack's Ory services first.

```sh
export POSTGRES_PORT=55432
S="docker compose -p haputele-spike --profile ory -f docker-compose.yml -f ory/spikes/subpath/compose.yml"
eval "$S up -d --wait kratos hydra caddy"
KRATOS_PUBLIC=http://localhost:8080/.ory/kratos/public KRATOS_BACKCHANNEL=http://localhost:4433 \
HYDRA_PUBLIC=http://localhost:8080/.ory/hydra HYDRA_BACKCHANNEL=http://localhost:4444 \
  python3 ory/smoke.py
sleep 60                                # Caddy allows 10 recovery POSTs a minute per IP
python3 ory/spikes/recovery/run.py      # recovery and setup codes
eval "LOGIN_EVENTS=5 RECOVERY_EVENTS=3 RECOVERY_GLOBAL_EVENTS=5 $S up -d --wait --force-recreate caddy"
python3 ory/spikes/subpath/probe.py     # allowlist, path tricks, cross-site writes, limits
eval "$S -f ory/spikes/admin-network/compose.yml up -d --wait kratos hydra caddy kratos-admin-relay hydra-admin-relay"
sh ory/spikes/admin-network/check.sh    # then rerun smoke.py
eval "HOOKS=hooks-async.yml $S -f ory/spikes/admin-network/compose.yml -f ory/spikes/webhook/compose.yml up -d --wait --force-recreate kratos hook"
python3 ory/spikes/webhook/run.py       # also with HOOKS=hooks.yml
eval "$S -f ory/spikes/admin-network/compose.yml -f ory/spikes/webhook/compose.yml down -v"
```

| Question | Result | Changed in the plan |
|---|---|---|
| Can Kratos and Hydra live on sub-paths of one origin? (D19) | Yes. The full smoke test passes through Caddy with sub-path base URL and issuer. | §2.7; D19 decided |
| Which public paths does a browser need? (D1) | 10 Kratos paths and 2 Hydra paths carry login, recovery, setup codes, settings, consent and logout. `probe.py`: 25 other paths and 17 path tricks (`..`, encoded slashes, `//`, case, `;`, NUL) get a 404 or 400. | §8.5 allowlist |
| Can Caddy refuse cross-site writes? | Yes: a login or recovery POST with `Sec-Fetch-Site: cross-site` or `same-site`, or a foreign `Origin`, gets a 404; a same-origin one reaches Kratos. | §2.5 |
| Can Caddy rate-limit Kratos? (§3.7) | Yes, with `caddy-ratelimit` v0.1.0 built into Caddy 2.10.2: 429 plus `Retry-After` past a per-IP limit, GETs unaffected. A zone keyed on a fixed string is a global cap: a second client address was cut off by it while under its own limit. Limits run before routing, so refused requests count. | §3.7; Phase 3 builds the image |
| Can the admin APIs be reachable from `api`, Kratos and Hydra but not from Caddy? (§2.7) | Yes, with an internal `ory_admin` network, fixed addresses, `serve.admin.host` and aliases. From Caddy, neither admin API answers by name, alias or address; the smoke test passes. | §2.7, §8.1 |
| Can only the app start recoveries, so it can throttle them? (#197's design) | **No.** An expired admin-issued flow, opened on the public recovery path, comes back as a fresh public flow, even with `selfservice.flows.recovery.enabled: false`. A live one accepts another address given a `csrf_token` from any login flow, because the token is per cookie. Only `selfservice.methods.code.enabled: false` stops this, and it also stops admin codes. Neither is a takeover by itself: the code goes to the owner's mailbox, and the attacker's own code then signs no one in. (The review first reported a takeover because its script read the victim's mailbox in Mailpit.) But each reopens unthrottled guessing. | Recovery public, limited at Caddy (§3.7) |
| Can setup codes replace admin-set passwords? (D28) | Yes. A code on a password-less identity, real or placeholder address, leads through Caddy to the settings flow, where Kratos's policy applies (`4000034` breached, `4000031` too similar to the email), and the user signs in. Nothing is mailed. A disabled identity can't redeem one (401). Kratos won't delete an identity's only password (400 "You cannot remove the last first factor credential"), so a reset overwrote it with random bytes through `PUT`, which then fails at login. #220 replaced that with deleting the identity, because an earlier code still redeems after a later one has been used. | §3.3, §3.4, §5.2(g) |
| Does `credentials.password.updated_at` track password changes? (D26) | Yes for recovery and settings changes [verified-live, #222; Phase 0 had said no]. Also for any email change, PATCH included (the email is the password's identifier), though the PATCH's response still shows the old value; not for a `state` PATCH or an admin recovery code. An admin `PUT` of a password recreates the credential, so `created_at` moves too and it reads as never written. A password-less identity's is its creation time. | §5.2(r); the app re-stamps `sessions_revoked_at` after its own email changes, and reads `updated_at == created_at` on the credential as "no password chosen" |
| What happens when the password webhook fails? (D26) | Synchronous: 3 attempts (about 0, 1 and 3 s); the password is saved but other sessions survive, the user sees the internal URL, and a recovery fails outright. Asynchronous after `revoke_active_sessions`: the user always succeeds and the revocation runs; 3 attempts at the same times, and a retry reached a receiver restarted mid-way. | §5.1 (async, revoke first); reconcile is the guarantee |
| Can the app start recovery itself? | Not through a server-created self-service flow: the browser ends with no session. Admin codes work: lookup by email ignores case, 5 wrong codes kill a flow, codes expire as set, and a newer code doesn't cancel an older one. | Setup codes (§3.3) |
| Do the callback's redirect and cookies survive the dev rewrite? | Yes: 302/303, an external `Location` and four `Set-Cookie` headers pass through `next dev` unchanged. Production doesn't use the rewrite: Caddy proxies `/api` to FastAPI. Checked by hand. | §2.7 |
| What does a custom renderer need? (D10) | Four node kinds and flow or field messages; `@ory/client-fetch` 1.22.66 works once it sends `Accept: application/json`. Checked by hand. | §3.6 |

Files:
- `ory/spikes/subpath/`: the Caddyfile (allowlist, cross-site block, per-IP and global limits), the compose override, and `probe.py`.
- `ory/spikes/caddy/Dockerfile`: Caddy 2.10.2 with `caddy-ratelimit` v0.1.0, both pinned.
- `ory/spikes/recovery/run.py`: recovery, setup codes, resets, and the respawned and re-pointed flows.
- `ory/spikes/admin-network/`: the `ory_admin` override and `check.sh`.
- `ory/spikes/webhook/`: receiver, synchronous and asynchronous hook configs, driver.
- `ory/smoke.py`'s public and back-channel URLs can be overridden; it fetches flows by ID and gives an invitee and a placeholder-address user their first password with setup codes.

## Appendix D. SSO spike (SSO-1a, #258)

On Kratos and Hydra v26.2.0 with `navikt/mock-oauth2-server` 8.0.1 as the institution's IdP, 2026-12-10. Everything runs on its own network with nothing published, in-memory, so it can't clash with a dev stack. Kratos reads a copy of the config from a volume, so the hot-reload check never touches the repo's files:

```sh
S="docker compose -p haputele-sso-spike -f ory/spikes/sso/compose.yml"
$S run --rm driver      # ory/spikes/sso/spike.py; PASS/FAIL lines, exits 1 on a failure
$S down -v
```

Every one of the following is a check, and all pass:
- **The login form** lists every configured provider as an `oidc` node (`provider=clinic-a`, label "Sign in with Clinic A"). The page chooses which to show; submitting `method=oidc` and `provider=<id>` works without one.
- **Starting an SSO sign-in** answers 422 with the IdP's authorize URL. Kratos adds PKCE (S256), the configured scopes, and `login_hint` from `upstream_parameters`. The IdP's redirect URI is `<public base_url>/self-service/methods/oidc/callback/<provider id>`.
- **An unlinked SSO login** returns to the login page, its flow now carrying message 4000001 ("Registration is not allowed because it was disabled"). No identity is created, the existing account doesn't get the subject, and there's no session (§9.3).
- **Linking from settings:** the settings flow offers `link=clinic-a`. Submitting it goes to the IdP and back to `/settings` with state `success` and message 1050001. The identity gains the identifier `clinic-a:<subject>`, and its traits stay as they were, though the IdP's email claim differed. Once linked, the flow offers `unlink=clinic-a`, which works while the password remains.
  - Seen again on v26.2.0 for #263: the link's return is the same flow id with `active: "oidc"`, its `ui.action` naming a fresh flow; an unlink answers 200 with 1050001 and no `active`, like a password change. Both take a JSON body without `csrf_token` (the SDK sends none for `method=oidc`), and both need a privileged session (403 `session_refresh_required`). After that refresh Kratos finishes the submission itself: a link goes straight on to the IdP, an unlink is done by the time the browser is back at the flow. Ending a Hydra login session by `sid` also ends the Kratos session it was accepted with (Hydra calls Kratos's `DELETE /admin/sessions/{id}`).
- **Through Hydra:** an SSO sign-in reaches the app as the linked account, with `amr: ["oidc"]` in the consent request and the ID token; a password sign-in has `amr: ["password"]`. Neither has an `acr`, and neither the consent request (its `context` is empty) nor the ID token names the provider (§9.3).
- **An admin preset subject** (`credentials.oidc.config.providers[{provider, subject}]`) is accepted by the admin API, and that subject then signs in as the identity.
- **A disabled identity's SSO login** ends on the error page: 401 "identity is disabled", no session.
- **A new provider** in a new `kratos.yml` renamed into place, as Ansible writes it, appeared in a new login flow within a few seconds, without a restart.

Files: `ory/spikes/sso/compose.yml`, `kratos/kratos.yml` (the dev config's shape plus the OIDC method), `kratos/oidc.jsonnet`, `hydra.yml` and `spike.py`.
