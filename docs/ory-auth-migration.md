# Moving HapuTele auth to Ory Kratos and Hydra

**Status:** proposed design, revised after an independent code review and a security review (2026-11-25), and again after a review of this plan and of the Phase 0 spikes (2026-12-08). That review found an account takeover in Kratos recovery, so recovery and password changes move into the app (D28, open). Phase 1 (revocable sessions, no Ory) shipped in #213. The dev Ory stack (`ory/`, the `ory` profile of `docker-compose.yml`) runs and passes `ory/smoke.py`. No app code uses Ory yet.

**Evidence labels**
- **[code]**: checked in this repo.
- **[src]**: checked in Ory source or its OpenAPI spec at tag `v26.2.0`.
- **[docs]**: checked in official docs; URL given.
- **[verified-live]**: confirmed on the dev stack, by `ory/smoke.py`, the security review (Appendix A) or the Phase 0 spikes (Appendix C). Two Phase 0 checks were done by hand and have no script: the Next.js rewrite (§2.7) and the renderer's node kinds (§3.6). Phase 2 checks them again.
- **[inferred]**: reasoning or estimate, not verified. Phase 0 settled the ones that shaped the design; the rest get checked during implementation.

---

## 1. Summary

**Goal:** stop storing and checking passwords ourselves, and make room for institutional SSO.

**Architecture:** self-hosted Kratos v26.2.0 and Hydra v26.2.0.
- **Kratos** owns identities, password hashes and the login flow. It is also where institutional SSO plugs in, and it acts as Hydra's login provider.
  - **Its recovery and settings flows are off (D28).** The app sends invites and reset links, runs the set-password and change-password pages, and writes each password through Kratos's admin API. An expired recovery flow can be turned into a takeover of any account, even with recovery disabled (Appendix C).
- **Hydra** is the OIDC provider.
- **FastAPI** becomes a confidential OIDC client of Hydra (a backend-for-frontend, BFF). It runs the authorization-code flow with PKCE and validates the ID token once, in the callback. It then maps the token's `sub` to an account and mints the **existing** app JWT and CSRF cookies.

**What stays the same:**
- `require_role` and every role check;
- the double-submit CSRF pattern and the frontend API clients;
- `username` as the key of `accounts` and of every foreign key that references it.

**What's new for users:**
- Staff sign in with their **email**. Every account must have one, but it is **never verified**, because many rural staff have no working mailbox.
- Admins can still set passwords. Anyone with a working mailbox can reset their own password by email.
- Disabling an account or changing a password ends that user's sessions immediately.
- **Hard cutover:** no accounts, passwords or sessions carry over. Everyone gets a new account (§7).

**Effort:** core **27–39 person-days**; OIDC SSO **+5–8** (§9).

**Preconditions:**
- **Fix production secrets delivery and backups first** (§8.3, issue #121). Adding a secret today replaces the VM, and the database lives on that VM's disk with no backups.
- **Rate-limit login and the app's password requests before cutover** (§3.7). Self-hosted Kratos has no rate limiting.
- **Run free OSS Ory only** (D1, decided). From 2027 OSS ships twice a year, and security fixes wait for the next release ([docs](https://www.ory.com/docs/oss/commitment)). §8.5 lists what we do instead.

---

## 2. Architecture

### 2.1 Who does what

- **Kratos:** identities (`traits.email`), bcrypt password hashes, the self-service login flow, and later inbound SSO through its OIDC method. Recovery, the code method, the settings flow's public paths and the courier are off (D28).
- **Hydra:** an OAuth2/OIDC provider with no user store. It sends login to Kratos through `urls.login` and a `login_challenge` ([docs](https://www.ory.com/docs/hydra/concepts/login)).
  - **It doesn't federate inbound.** Institutional IdPs connect to Kratos. Hydra only sees the result: Kratos accepts Hydra's login request with `subject` set to the identity ID and `amr` set to the Kratos methods [src `hydra/hydra.go`].
- **The app:** roles, the account roster, doctor profiles and approval, ownership checks, password links (invites and resets) and every password change, transactional mail through Resend, the first-run setup wizard, and its own session cookie.
  - **Roles never become Kratos traits,** and Kratos makes no authorization decisions.
- **Out of scope, but possible later:** partner OAuth2 clients (opaque tokens plus introspection), machine-to-machine `client_credentials`, and "Sign in with HapuTele". Keto isn't adopted.

### 2.2 Login flow (dev URLs)

| Step | What happens | Evidence |
|---|---|---|
| 1 | `/login` without a challenge navigates to `/api/auth/login?next=…`. FastAPI creates `state`, `nonce` and a PKCE verifier, stores them in a signed, per-`state` `oidc_tx_<state prefix>` cookie (so two tabs can log in at once), and 302s to `http://localhost:4444/oauth2/auth` (`response_type=code`, `scope=openid`, S256). | flow [verified-live]; cookie [inferred] |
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
  - Every app-signed token carries a `typ` claim (`session`, `oidc_tx`, `setup`), and each decoder checks it (since Phase 1 for `session` and `setup`). They share `JWT_SECRET`.
- **Lifetime:** `exp = min(now + JWT_EXPIRE_MIN, auth_time + Kratos session lifespan)`, which is 8h.
  - **No refresh tokens.** With the client's scope limited to `openid`, Hydra issues none [verified-live].
  - **No `prompt=none` iframe.** When the app JWT expires, the existing 401 → `/login` → `/api/auth/login` path signs the user in again. This is silent while the Kratos session is alive.
  - **Hydra doesn't persist login sessions for Kratos-driven logins.** `hydra_oauth2_authentication_session` stays empty, so silent re-login depends only on the Kratos session [verified-live]. The `auth_time` cap is therefore close to redundant; the real bound is the Kratos session lifespan. Keep it as a backstop.
- **Revocation: `accounts.session_version`,** carried as the `sv` claim and checked in `current_user` with one primary-key read.
  - **What bumps it:** admin disable, delete and "sign out everywhere"; every password change, whether an admin sets it, the user follows a link, or the user changes it; doctor reject, deactivate and purge.
  - **Every password change goes through the app** (D28), which bumps `sv` and ends the identity's Kratos sessions in the same request. Nothing else can change a password, so there's no webhook to lose and no reconcile job to back it up.
  - **A token without `sv` is invalid.** Deploying Phase 1 therefore signs everyone out once.
  - **Not covered by `sv`:** LiveKit tokens, S3 presigned URLs and the setup JWT keep working until they expire. Keep their lifetimes short.
- **Username and role come from the app DB,** looked up by `sub`.
  - Role never goes into the token: it would go stale within a session and leak to any future partner client.
  - `preferred_username` is injected at consent, for logs and display only [verified-live].
- **The primary-key read also stops other app tokens being used as sessions.** The setup JWT is signed with the same secret, but it has no matching account and no `typ: session`.
- **Only the ID token is validated, once, in the callback.**
  - Use `PyJWKClient` on `http://hydra:4444/.well-known/jwks.json`, refetching when an unknown `kid` appears.
  - Access tokens aren't used. Future partner APIs should use opaque tokens plus introspection.

### 2.4 Logout

1. `POST /auth/logout` requires the CSRF check but **not a valid session**. Otherwise a revoked session would get a 401, the frontend would go to `/login`, and the live Kratos session would sign the user straight back in.
   - It clears the app cookies and returns `{redirectTo}`, a Hydra `/oauth2/sessions/logout?id_token_hint=…&post_logout_redirect_uri=…/login&state=…` URL.
   - Sessions minted by first-run setup have no `oidc_idt` and no Kratos session, so `redirectTo` is just `/login`. A Hydra logout without a hint skips the handler and goes straight to `/login` anyway [verified-live].
2. Hydra **always** redirects to `urls.logout?logout_challenge=…`, even with `skip_logout_consent: true` on the client [verified-live].
3. The logout-challenge handler accepts only when `rp_initiated` is true and the client is ours.
4. Because `urls.identity_provider.url` is set, Hydra also ends the Kratos session [verified-live].

### 2.5 CSRF

- **The app API keeps double-submit.** The callback mints the `csrf_token` cookie.
  - There's no name clash: Kratos's cookie is `csrf_token_<hash>`, while `readCookie` matches the exact prefix `csrf_token=` (`frontend/src/lib/api.ts:57-60`).
  - Also check `Origin` and `Sec-Fetch-Site` on unsafe methods.
  - D19 keeps Kratos and Hydra on the app's origin, so no sibling host can set the CSRF cookie. If they ever move to an `auth.` subdomain, bind the token to the session with an HMAC.
- **The OIDC leg** is protected by `state`, PKCE and `nonce`.
- **Kratos and Hydra protect their own flows.** Kratos uses its anti-CSRF cookie plus the `csrf_token` UI node, which our screens must submit.
  - **Caddy also refuses cross-site writes** to the Ory paths: a POST with `Sec-Fetch-Site` other than `same-origin` or `none`, or a foreign `Origin`, gets a 404 [verified-live, Phase 0]. Kratos's token is per cookie, not per flow, so a token from one flow is accepted on another (Appendix C).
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
  - **Not from `api`'s entrypoint, and `api` doesn't depend on Hydra.** The entrypoint runs under `set -e`, so a step there that waits for Hydra would keep the whole app down whenever Hydra is, even for users with a valid session. `api` starts on its own. Only `/auth/login`, the callback and the consent and logout handlers need Hydra, and they answer 503 `identity_unavailable` while it's down.
- **For SSO:** every login, password or SSO, reaches the app as the same kind of ID token. Its `amr` claim (`password` or `oidc`) lets the callback enforce "SSO required for institution X" (§9.3).

### 2.7 Routing and cookies

- **Dev (as built):** the frontend calls Kratos's public API at `http://localhost:4433` cross-origin, with CORS for `http://localhost:3000` and credentials. Hydra is at `http://localhost:4444`. All ports bind to loopback.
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
- **Never expose the admin ports** (4434 and 4445). They are unauthenticated: the Kratos admin API can create identities and set passwords, and the Hydra admin API can accept a login for any subject.
  - In prod, publish no admin ports at all ([production checklist](https://www.ory.com/docs/kratos/guides/production)).
  - **A separate network isn't enough by itself.** Compose networks attach to containers, not to listeners: Kratos and Hydra must share a network with Caddy for their public ports, and an admin listener on `0.0.0.0` answers there too. Kratos and Hydra also call each other's admin APIs (`oauth2_provider.url`, `urls.identity_provider.url`), so both need the internal network, not only `api`.
  - **So:** put `api`, `kratos` and `hydra` on an internal `ory_admin` network with fixed addresses, and bind each admin listener to its container's `ory_admin` address (`serve.admin.host`). `api` and the cross-calls use aliases that exist only on that network (`kratos-admin:4434`, `hydra-admin:4445`). Caddy, the frontend and LiveKit never join `ory_admin`.
  - **Verified** [verified-live, Phase 0]: from Caddy's container, neither admin API answers by service name, alias or address, while Kratos and Hydra reach each other through the aliases and the whole smoke test passes. Health checks move to the public port, since the admin listener no longer answers on `127.0.0.1`. `ory/spikes/admin-network/` reproduces it.
  - Dev publishes them on loopback, for the smoke test.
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
            "credentials": { "password": { "identifier": true } }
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
- **Users can't change anything in Kratos.** Registration and the `profile` method are disabled, and the settings flow isn't served (D28). Only the admin API writes traits and passwords, and only the app calls it.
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
  - **The app never sends mail there:**
    - placeholder accounts can't be invited, only given a password;
    - self-service recovery refuses the domain with the normal response (§3.7);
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
- **Invites are the sharper edge:** a mistyped invite hands a stranger a link to an account that already has its role.
- **Mitigations:**
  - placeholder addresses only at `haputele.local`, which can't receive mail (D24);
  - the account form asks the admin to confirm the address and warns when it's on a public provider;
  - invites expire after 24h, and admin and sys-admin accounts can't be invited; an admin sets their password (D25);
  - throttled recovery (§3.7).
- **Doctors are lower risk:** their address is the one their onboarding invite reached.

### 3.3 Account lifecycle

| Action | Design |
|---|---|
| **Set a password** (every path below) | `NewPassword`, then `sv++` and commit, then `PUT /admin/identities/{id}` with the password, then `DELETE /admin/identities/{id}/sessions`, and stamp `accounts.password_set_at` [verified-live]. The admin API skips Kratos's own policy and accepts anything, even `"a"`, so `NewPassword` is the only check (§4, row 2). |
| **Create an operating account** | The admin enters an email and a role, then chooses either **set a password** (as today; the only option for a placeholder address or an admin role) or **send an invite** (health workers only, D25). An invite is a password-less identity plus a password link (24h) that the app emails through Resend; the user chooses a password on the app's `/password/{token}` page. The account shows "awaiting setup" until then. |
| **Reset a password** | The admin either sets a new password or sends a reset link. Who may reset whom is unchanged: admins reset health workers; only the sys-admin resets admins. Whether to force a change at the next login is D27. |
| **Self-service password change** | The app's "Account security" page asks for the current and the new password. The app checks the current one with a Kratos API login flow over the internal network, then ends the session that check created [verified-live], throttled per account (§3.7). This browser's app cookie is re-minted with the new `sv`; every other session ends. The sys-admin's own password change moves here, so `_self_editable_account`'s password path now needs the current password. |
| **Self-service recovery** | The app's `/forgot-password` page posts the email to the app, which throttles it (§3.7). For a real, active, non-placeholder account it emails a reset link (30 minutes); every other address gets the same response and no mail. The link opens `/password/{token}`. |
| **Password links** | A `password_links` row per invite or reset: 32 random bytes, stored as a SHA-256 hash, single use, expiring; issuing one revokes the account's older live links, as `doctor_invites` does today. Changing the account's email also revokes them. Doctors keep their `doctor_invites` rotation links, which work the same way. |
| **Disable / enable** | Stamp `disabled_at` and bump `sv`, then set the identity `inactive`, which revokes its Kratos sessions ([docs](https://www.ory.com/docs/identities/model/activate-deactivate-user-login-state)). Enable sets it `active`; the user signs in again. |
| **Delete an operating account** | Check references, delete the app row, then delete the identity. |
| **Legacy doctor create** | As for operating accounts: with a password, or with a rotation link, as today. The username is derived; `DoctorCreate.username` goes. Auto-approved, as today. |
| **New-doctor invite by email** | Unchanged: the invite token, the `/doctor-onboarding/{token}` page and the "invited" queue stay. |
| **New-doctor onboarding submit** | The app validates, stores files in S3, creates the identity with the doctor's email and chosen password, then creates the `accounts` and `Doctor` rows with `approved_at = NULL`. The form no longer asks for a username. |
| **Pending approval** | The identity stays active. The callback refuses to mint a session and redirects to `/login?error=account_pending_approval`, which shows the message (D5). `current_user` needs no doctor-status check: a doctor can't get a session while pending, and every later change of status (reject, deactivate) bumps `sv`. |
| **Approve** | App only. |
| **Reject** | `sv++`, the app tombstone, and `accounts.email` and `kratos_identity_id` set to NULL; then **delete the Kratos identity**, which frees the email for a reapply. |
| **Deactivate a doctor** | App flag and `sv++`, then (D4) identity `inactive`. |
| **Purge a rejected doctor** | Delete the app rows, then the identity if one still exists, revoke sessions, then delete the S3 objects. |
| **Admin changes a doctor's email or password** | Email: update the trait and `accounts.email`; it is now their login. Password: as in "Reset a password". |
| **"Awaiting setup" status** | `accounts.password_set_at IS NULL`. The app sets every password, so it knows. The roster also shows whether a live invite link exists. |
| **First-run sys-admin setup** | Keep the setup token, `/setup/verify-token`, the bearer JWT and `SetupRequiredMiddleware`. `/setup/initialize` takes an email, creates the identity (409 → `setup_email_taken`), commits the DB transaction, deletes the identity if the commit fails, and **keeps minting the app cookie directly** (D14). The wizard's next stage creates admin and health worker accounts with emails instead of usernames. |

### 3.4 Order of operations and compensation

There's no distributed transaction between Kratos and the app.
- **Actions that revoke access:** commit the app change, including `sv++`, first. A Kratos failure then leaves the user more locked out, never less.
- **Creates:** create the Kratos identity first, and delete it if the DB commit fails.
- **A daily drift check** (`identity_reconcile.py`, §5.2(r)) reports and fixes what's left. It isn't a security control: `sv` and `disabled_at` fail closed without it.

| Action | Order | If a step fails |
|---|---|---|
| Create operating account | validate → app pre-check → Kratos create → DB commit → (invite) link → email | DB fails → delete the identity. Kratos 409 → 422 `email_taken` |
| Set a password (admin, link or user) | `sv++`, commit → lock the link row, if any (`FOR UPDATE`), and check it's live → Kratos set password → end the Kratos sessions (and Hydra's, in case they're ever persisted) → mark the link used, stamp `password_set_at`, commit | Kratos fails → 503; the user is already signed out; the link still works; retry. The lock makes a link single-use: today's `consume_rotation` reads, then writes, so two concurrent submits can both succeed |
| Change own password | throttle → check the current password (API login flow, then end that session) → as above → re-mint this browser's cookie | Wrong password → 400, counted |
| Disable / enable | stamp `disabled_at` + `sv++`, commit → Kratos state | Log; the app still blocks; the drift check |
| Delete account | reference check → DB delete commit → Kratos delete | An orphan identity maps to nothing, so it's rejected; the drift check |
| Change email | Kratos trait update → DB commit (`accounts.email`, and `doctor.email` for doctors; revoke live links) | DB fails → restore the old trait; Kratos 409 → 422 `email_taken` |
| Legacy doctor create | Kratos create → DB commit → (invite) `DoctorInvite` link → email | DB fails → delete the identity |
| Reissue setup link | `DoctorInvite` row → email | — (app only) |
| New-doctor onboarding | token check → S3 → Kratos create → DB commit | DB fails → delete the identity |
| Approve | app only | — |
| Reject | `sv++` + tombstone + email and identity ID set to NULL, commit → Kratos delete → revoke | The drift check |
| Deactivate | `sv++` + flag, commit → Kratos inactive → revoke | The drift check |
| Purge | DB delete commit → Kratos delete → revoke → S3 | Log; the drift check |
| First-run setup | Kratos create → DB tx → app cookie | DB fails → delete the identity |

### 3.5 Mail

- **The app sends all mail,** password links included, through the Resend API, like doctor invites and approval mail. Every message passes the `email_suppressions` gate and lands in `notification_log`.
- **Kratos sends nothing, in dev or prod:** recovery and the code method are off (D28), so there are no SMTP settings, no courier templates, no `--watch-courier` and no Mailpit.
- **Templates to change:**
  - `doctor_approved.{txt,html}` say "sign in using the username"; they should say the email.
  - **New:** an operating-account invite (24h) and a reset link (30 minutes), both opening `/password/{token}`. The doctor rotation templates stay as they are.

### 3.6 UI

**Recommended: custom screens on `@ory/client-fetch`** (D10).
- **Why:** the app has a design system, Storybook and a Sinhala translation branch. Kratos UI messages carry numeric IDs that map into `frontend/src/lib/error-codes.ts`.
- **Kratos screens:** login (email + password, plus institution buttons later), an error page, and logout.
- **App screens, not Kratos flows (D28):** `/forgot-password` (email), `/password/[token]` (choose a password from an invite or reset link) and "Account security" (current and new password). They use the app's own forms and `NewPassword` messages.
- **The renderer is small** [verified-live, Phase 0]. Login produces four node kinds: a hidden `csrf_token` input, a text input (`identifier`), a password input and a submit button. Messages come on the flow and on nodes. The login message IDs need Sinhala and Tamil copy, starting with `4000006` (wrong credentials).
- **`@ory/client-fetch` must send `Accept: application/json`** (`new Configuration({headers: …})`). Without it, Kratos answers browser-flow calls with a 303 to the UI page instead of JSON [verified-live, v1.22.66].
- **Ory Elements isn't worth it:** `@ory/elements-react` is Apache-2.0 and supports React 19, but `@ory/nextjs` documents only Ory Network/OEL and calls its middleware not for production ([README](https://github.com/ory/elements/blob/main/packages/nextjs/README.md)), and the renderer above is a day's work.
- **Start Kratos flows by navigating, not by `fetch`.** A JSON request that starts a login while a Kratos session exists gets 400 "valid session detected" [verified-live]. A browser navigation with a `login_challenge` lets Kratos hand the existing session to Hydra.

### 3.7 Throttling login and password requests (required before cutover)

**The problem** [verified-live, security review]:
- Login has no lockout: 60 wrong passwords in a row all got a plain 400, paced only by bcrypt at about 3.6 a second.
- Self-hosted Kratos has no built-in rate limiting [inferred; [issue #3037](https://github.com/ory/kratos/issues/3037)].
- **Kratos recovery couldn't be fixed by limits, so it's gone (D28).** Its 6-digit codes could be brute-forced in about 2 hours. Worse, an expired admin-issued recovery flow, opened on the public recovery path, comes back as a fresh flow that accepts any address. That gives a code for, and a session in, someone else's account. Turning recovery off doesn't stop it; only turning off the code method does, and then Kratos can't send invites either (Appendix C).

**Design:**
1. **No codes to guess.** Password links carry 32 random bytes, are stored hashed, expire, and work once (§3.3).
2. **Limits in the app,** counted in Postgres so a restart doesn't reset them:
   - `POST /auth/recovery`: per address (for example 3 an hour) and per client IP. This stops mail floods to a victim, and protects the Resend sender that also carries doctor invites.
   - The current-password check: per account (for example 5 failures in 15 minutes). It reaches Kratos server to server, so Caddy's limit doesn't see it.
   - The link pages (`/auth/password-links/{token}`): per client IP.
   - **The app needs the real client IP.** It runs `uvicorn` without `--proxy-headers` (`backend/Dockerfile:36`), so behind Caddy every request comes from Caddy's address. Start it with `--proxy-headers --forwarded-allow-ips=<Caddy's address>`, and key limits on `request.client.host`.
3. **Per-IP limits at Caddy on the login POST** (`/.ory/kratos/public/self-service/login`) [verified-live, Phase 0].
   - The stock image has no rate limiting. `ory/spikes/caddy/Dockerfile` builds Caddy 2.10.2 with `github.com/mholt/caddy-ratelimit` v0.1.0; past the limit it answers 429 with `Retry-After`, and GETs aren't limited. See the `rate_limit` block in `ory/spikes/subpath/Caddyfile`.
   - Clinic staff often share one public IP, so start generous (30 a minute per IP) and watch for 429s.
   - The limit runs before routing, so refused requests count too. Behind a CDN or another proxy, key on `{client_ip}` with `trusted_proxies` set, not `{remote_host}`.
4. **Cross-site writes are refused at Caddy** (§2.5).
5. **Residual risk:** per-account login lockout isn't available in Kratos OSS. Per-IP limits and bcrypt's cost are the defence until MFA (D11).

**Minor, same area:** a wrong password on a disabled identity gets the generic 400, but the right password gets a 401 with no message, so password spraying can tell which disabled accounts have which password [verified-live]. The per-IP limits blunt this.

---

## 4. Responsibility inventory

**K** = Kratos, **H** = Hydra, **A** = app, **K+A** = the app decides and calls the Kratos admin API.

| # | Responsibility | Where today [code] | After | Notes |
|---|---|---|---|---|
| 1 | Password hashing and storage (bcrypt `$2b$12$`) | `security.py:23-61`, `models.py:31` | K | Nothing is imported. Kratos uses bcrypt, cost 12, which is light on memory (§8.5). |
| 2 | Password policy (min 10, weak list, no edge whitespace) | `services/credentials.py:43-116`, `frontend/src/lib/credentials.ts` | A | Every password reaches Kratos through the admin API (D28), which skips Kratos's own checks (length, breached passwords, similarity to the email) and accepts anything [verified-live]. So `NewPassword` is the whole policy. Consider adding a breached-password check to it, through the k-anonymity range API of Have I Been Pwned. The username rules go. |
| 3 | Login | `routers/auth.py:55-80`, `frontend/src/app/login/page.tsx:77-88` | K + H (flow), A (UI) | By email, case-insensitive. The local login is deleted. |
| 4 | Post-login checks: disabled, doctor rejected, inactive or pending (`post_login_gate`, Phase 1) | `routers/auth.py:28-52` | A | In the callback, then on every request through `sv` and `disabled_at`. |
| 5 | Session issuance (HS256 JWT, 8h, HttpOnly cookie) | `security.py:64-77,107-138`, `config.py:49-59` | A | Unchanged cookie (`sv` and `typ` since Phase 1), minted in the callback, with `exp` capped by `auth_time`. |
| 6 | Session validation per request | `deps.py:70-103` | A | Unchanged. Since Phase 1 it reads the account once per request, for `sv`, role and `disabled_at`. |
| 7 | Logout and server-side revocation | `routers/auth.py:82-92`; `services/sessions.py` (`sv++`, Phase 1) | A + H + K | Hydra logout also ends the Hydra and Kratos sessions. |
| 8 | CSRF for the API | `security.py:97-104`, `deps.py:40-53`, `generated-api-client.ts:36-44` | A | Unchanged; the cookie is minted in the callback. |
| 9 | Role checks and management rights | `deps.py:106-112`, `routers/accounts.py:67-84` | A | Unchanged. |
| 10 | Record-ownership checks | `routers/appointments.py:57`, `availability.py:29`, `consultations.py:29`, `attachments.py:52`, `preconsult.py:201`, `services/capture.py:95-103` | A | Unchanged; `username` stays the key. |
| 11 | Sys-admin singleton | `alembic/versions/0006_system_init.py:63-64` | A | Unchanged. |
| 12 | First-run setup token and bearer JWT | `scripts/bootstrap_setup_token.py`, `routers/setup.py:61-98,153-169`, `middleware/setup_gate.py` | A | Unchanged; still needs `JWT_SECRET`. |
| 13 | Sys-admin creation at `/setup/initialize` | `routers/setup.py:172-266` | K+A | Creates the identity; still mints the app cookie (D14). |
| 14 | Operating-account roster, create, profile edit | `routers/accounts.py:134-313` | A + K+A | Adds `email`; drops the typed username. |
| 15 | Admin password reset | `routers/accounts.py:320-355`, `routers/doctors.py:805-811` | K+A | Set a password or send a reset link (§3.3). Who may reset whom is unchanged. |
| 16 | Sys-admin changes own password (no current-password check today) | `routers/accounts.py:255-273`, `frontend/src/components/sysadmin/self-account-form.tsx:35` | K+A | The "Account security" page, which checks the current password through Kratos (§3.3). |
| 17 | Disable / enable | `routers/accounts.py:357-387`, `models.py:33-37` | A + K+A | `disabled_at` and `sv++`, plus identity `inactive`. |
| 18 | Hard delete of an operating account | `routers/accounts.py:390-423` | A then K | The reference check covers `CaptureSession.created_by` since Phase 1. |
| 19 | Legacy doctor create, with or without password | `routers/doctors.py:114-208` | K+A | Without a password, it's a rotation link, as today. |
| 20 | Rotation invite and reissue | `routers/doctors.py:211-226,495-525`, `services/doctor_invites.py:58-85,254-284`, `routers/doctor_onboarding.py:140-150` | A (+K to set the password) | Unchanged, except that `consume_rotation` sets the password through the identity service instead of `hash_password`, and locks the invite row (§3.4). |
| 21 | New-doctor invite by email | `routers/doctors.py:229-341`, `services/doctor_invites.py:88-234` | A | Unchanged. |
| 22 | New-doctor onboarding submit | `routers/doctor_onboarding.py:152-197`, `services/doctor_invites.py:287-379` | K+A | No username field. |
| 23 | Approve, reject, reapply | `routers/doctors.py:344-492` | A (+K on reject) | Reject deletes the identity. |
| 24 | Deactivate a doctor | `routers/doctors.py:847-857` | A (+K, D4) | |
| 25 | Purge a rejected doctor | `routers/doctors.py:860-899` | A + K | Must also delete any identity, or PII stays in Kratos. |
| 26 | Doctor email change by admin | `routers/doctors.py:779-834` | K+A | It changes the doctor's login. |
| 27 | Transactional mail and suppression list | `services/email.py:79-186` | A | Unchanged. |
| 28 | `/auth/me`, `/sysadmin/me` | `routers/auth.py:95-97`, `routers/sysadmin.py:41-55` | A | Unchanged. |
| 29 | Frontend bootstrap, logout, 401 redirect | `frontend/src/lib/auth.tsx:58-107`, `generated-api-client.ts:46-55` | A | Logout navigates to `{redirectTo}`. |
| 30 | LiveKit identity `hw-{username}` | `routers/preconsult.py:186-206` | A | Unchanged. |
| 31 | Rate limiting on login, setup and password requests | none (`routers/setup.py:9-11` TODO) | A + proxy | Required before cutover (§3.7). |

**Covered from the closed PR #170** (doctor password recovery):
- **Short-lived recovery with the same response for unknown addresses:** the app's reset links (30 minutes), with PR #170's per-IP limiter as part of §3.7. Issuing a link revokes the account's older ones.
- **A password change logs out every device:** `sv++` and ending the Kratos sessions, on every path (§3.3).
- **Self-service change with the current password:** the "Account security" page.
- **Per-request disabled check:** `current_user`.
- **Reject passwords over 72 bytes:** Kratos's bcrypt hasher rejects them ([src](https://github.com/ory/kratos/blob/v26.2.0/hash/hasher_bcrypt.go)), and the app's `NewPassword` mirrors the rule.
- **Dropped by decision:** recovery only to verified emails. Emails are never verified (§3.2).

---

## 5. Implementation spec

### 5.1 Configuration

**Already in `ory/` and verified live:**
- **Kratos:**
  - the email-only identity schema, with verification disabled;
  - registration and the profile and link methods disabled;
  - recovery and the code method off, and no courier (D28);
  - bcrypt cost 12; `session.lifespan: 8h`;
  - `oauth2_provider.url: http://hydra:4445` with `override_return_to: true`.
  - **Finding:** `override_return_to` requires Hydra's public URL in `selfservice.allowed_return_urls`. Without it, the login flow returns 400 `self_service_flow_return_to_forbidden`.
- **Hydra:**
  - `urls.login`, `urls.consent`, `urls.logout`, `urls.error` and `urls.post_logout_redirect`;
  - `urls.identity_provider.url: http://kratos:4434`, so logout through Hydra ends the Kratos session;
  - `oauth2.pkce.enforced: true`; public subject identifiers.

**To add with Phase 2:**
- **No Kratos webhooks.** Every password change goes through the app (D28). Appendix C records how the synchronous and asynchronous variants failed, in case SSO linking or MFA brings the settings flow back (D11, D17).
- **Hydra handler URLs (D18):** `urls.consent` → `http://localhost:3000/api/auth/consent` and `urls.logout` → `http://localhost:3000/api/auth/logout/challenge`. The dev config still points at `/consent` and `/logout` pages.
- **Error page:** `flows.error.ui_url` and Hydra `urls.error` point at `/error`. If the Next.js route has to move (see §5.3), change both.

**`api` service env:**

| Variable | Dev value or purpose |
|---|---|
| `KRATOS_ADMIN_URL` | `http://kratos:4434` (prod: `http://kratos-admin:4434`, §2.7) |
| `KRATOS_PUBLIC_INTERNAL_URL` | `http://kratos:4433`, for the current-password check (§3.3) |
| `HYDRA_ADMIN_URL` | `http://hydra:4445` (prod: `http://hydra-admin:4445`) |
| `HYDRA_PUBLIC_INTERNAL_URL` | `http://hydra:4444`, for the token endpoint and JWKS. The issuer host isn't reachable from inside the container. |
| `OIDC_ISSUER` | `http://localhost:4444/` |
| `OIDC_CLIENT_ID` | `haputele-web` |
| `OIDC_CLIENT_SECRET` | secret |
| `OIDC_REDIRECT_URI` | `http://localhost:3000/api/auth/callback` |
| `OIDC_POST_LOGOUT_REDIRECT_URI` | `http://localhost:3000/login` |
| `PASSWORD_RESET_TTL_MIN`, `ACCOUNT_INVITE_TTL_HOURS` | `30`, `24` (D25) |
| `KRATOS_SESSION_LIFESPAN_MIN` | `480` |
| `PLACEHOLDER_EMAIL_DOMAIN` | `haputele.local` (D24) |

**Frontend build:** `NEXT_PUBLIC_KRATOS_PUBLIC_URL` is inlined at build time, but `frontend/Dockerfile:18-21` and `docker.yml:334-339` pass only the API URL and timezone. Default it to the relative `/.ory/kratos/public`, and add a build arg for dev.

### 5.2 Backend, file by file

- **(a) `requirements.txt`**
  - Move `httpx` to runtime.
  - Use `PyJWT[crypto]`, since RS256 and `PyJWKClient` need `cryptography`.
  - No Ory Python SDK: the PyPI clients lag at 25.4.0, and about 15 endpoints are needed, so write thin httpx clients.
- **(b) `config.py`:** add the env settings above. `JWT_SECRET` and `JWT_EXPIRE_MIN` stay: they sign the app cookie, the setup JWT and `oidc_tx`.
- **(c) `security.py`**
  - Phase 1 (done) added `sv`, `typ` and the required claims. Phase 2 adds `expires_at=None` to `create_token`, for the `auth_time` cap.
  - Add helpers for the per-`state` `oidc_tx_<prefix>` cookie (10 min, HttpOnly, Lax, `typ: "oidc_tx"`, deleted once used) and the `oidc_idt` cookie (`Path=/api/auth/`).
  - `clear_session_cookies` also clears `oidc_idt`.
  - `hash_password`, `verify_password` and the `bcrypt` dependency are deleted, along with their callers in `auth.py`, `accounts.py`, `doctors.py`, `setup.py`, `doctor_invites.py` and `demo_invite.py`.
- **(d) `deps.py`:** done in Phase 1. `current_user` reads the account once and checks `sv`, role and `disabled_at` (`deps.py:70-103`). `require_role` is unchanged.
- **(e) `models.py`**
  - **Phase 1 (done):** `Account.session_version`, random at creation, so a recreated username can't match an old token.
  - **Phase 2:** `Account` adds `email` (nullable, lowercased, partial unique index `WHERE email IS NOT NULL`), `kratos_identity_id` (UUID, nullable, unique), `password_set_at` and `must_change_password` (D27), and drops `password`.
  - New `PasswordLink` (`password_links`): `username` (FK, `ON DELETE CASCADE`), `purpose` (`invite` or `reset`), `token_hash` (unique), `issued_by`, `issued_at`, `expires_at`, `consumed_at`. New `AuthEvent` (`auth_events`, §8.7).
- **(f) Alembic** (head is `0019`). Schema only; no data is migrated:
  - `0019_account_session_version` (Phase 1, done);
  - `0020_account_identity` (Phase 2);
  - `0021_institutions` (SSO-1).
- **(g) New `services/identity.py`**
  - **`IdentityProvider` protocol:** `create(email, password=None)`, `set_password`, `check_password`, `set_email`, `set_active`, `delete`, `revoke_sessions`.
  - `set_email` writes `accounts.email`, and `doctor.email` for a live doctor.
  - **Implementations:** `OryIdentityProvider` (the Kratos admin API) and `FakeIdentityProvider` (tests).
  - **Exceptions:** `IdentityConflict` (→ 422 `email_taken`) and `IdentityUnavailable` (→ 503).
  - Exposed as a FastAPI dependency, so tests can override it.
  - **`OryIdentityProvider` calls:**
    - `POST /admin/identities`, then write back `kratos_identity_id`;
    - password change: `GET`, then `PUT /admin/identities/{id}` (PUT replaces the whole identity, so send traits and state back) [verified-live];
    - `PATCH /admin/identities/{id}` on `/state` or `/traits/email`;
    - `DELETE /admin/identities/{id}`, treating 404 as success;
    - `DELETE /admin/identities/{id}/sessions`, plus Hydra `DELETE /admin/oauth2/auth/sessions/login?subject={id}`;
    - `check_password`: `GET /self-service/login/api`, then `POST /self-service/login?flow=…` with the email and password, on `KRATOS_PUBLIC_INTERNAL_URL`. 200 means right, 400 wrong, 401 inactive. On 200, `DELETE /admin/sessions/{id}` ends the session it created [verified-live].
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
    | `GET /auth/callback` | Check `state`, exchange the code, verify the ID token, look up the account by `sub`, run the gate. On failure, revoke sessions and 303 to `/login?error=<code>`. On success, mint the app JWT, CSRF and `oidc_idt` cookies and 303 to `next` (only paths starting with `/` and not `//`). |
    | `GET /auth/consent` | If the client is `haputele-web`, accept with `grant_scope ∩ {"openid"}`, `remember=true` and `preferred_username`. Otherwise reject with `consent_required`. |
    | `GET /auth/logout/challenge` | Accept if `rp_initiated` and the client is ours; otherwise reject and redirect to `/login`. |
    | `POST /auth/recovery` | §3.7: throttle per address and IP; look the email up in `accounts`; for a real, active, non-placeholder account, issue a reset link (30 min) and mail it. Always the same response. |
    | `GET /auth/password-links/{token}` | The link's purpose and the account's email, or 410 if it's used, expired or revoked. |
    | `POST /auth/password-links/{token}` | Set the password (§3.4), then 204. The user signs in afterwards. |
    | `POST /auth/password` | Change one's own password: current and new (§3.3). |

  - `POST /auth/logout` requires the CSRF check but not `current_user` (§2.4), and returns `{redirectTo}` instead of 204.
  - `GET /auth/me` is unchanged.
- **(j) `routers/setup.py`:** takes an email. Create the identity, then commit the DB transaction, deleting the identity if the commit fails. Keep minting the app cookie (D14), with `sv`.
- **(k) `services/doctor_invites.py`**
  - `issue_rotation` is unchanged.
  - `consume_rotation` sets the password through the identity service in the order of §3.4, locking the invite row.
  - `consume_new_doctor`: S3, then Kratos create, then DB commit; compensate with an identity delete.
- **(l) `routers/doctor_onboarding.py`:** the rotation branch is unchanged. The new-doctor submit schema drops `username`.
- **(m) `routers/doctors.py`**
  - `create_doctor` uses the provider; without a password it issues a rotation link, as today. `reissue_invite` is unchanged. `DoctorCreate.username` (`schemas.py:87`) goes; the username is derived.
  - `reject`: `sv++`, set `accounts.email` and `kratos_identity_id` to NULL, then delete the identity and revoke sessions.
  - `update_doctor`: password → `set_password` + `sv++` + revoke; email → `set_email`; `active` → `set_active`.
  - `delete_doctor` (D4): `sv++` + inactive.
  - `purge`: commit, then identity delete + revoke.
- **(n) `routers/accounts.py` and `routers/sysadmin.py`**
  - `AccountRow`, `AccountUpdateIn` and `/sysadmin/me` carry `email` (Phase 2, with the column).
  - `create`: email, role and either a password or `send_invite` (health workers only, D25); derive the username (D23); provider then commit, compensating on failure.
  - `reset`: set the password (§3.4), or issue a reset link and email it.
  - `disable` / `enable`: `sv++` on disable, commit, then `set_active`.
  - `delete`: commit, then identity delete.
  - The `_self_editable_account` password path requires the current password (§4, row 16).
- **(o) Unchanged:** `middleware/setup_gate.py`.
- **(p) `services/credentials.py`:** keep the 72-byte cap (`password_too_long`), already on `main` since `ce6580e`, because Kratos's bcrypt rejects longer passwords. Drop the username rules and add `NewEmail` (lowercased, ≤ 320): `EmailStr`, except that addresses at exactly `PLACEHOLDER_EMAIL_DOMAIN` pass through a targeted rule (§3.2). Use it everywhere an email is accepted, including `DoctorBase.email` (`schemas.py:76`) and `DoctorUpdate.email` (`schemas.py:191`).
- **(q) New `services/password_links.py`:** `issue(account, purpose, ttl)` revokes the account's live links and returns the raw token once; `peek(token)`; `consume(token, password)` in the order of §3.4. `set_email` calls `revoke_for(account)`.
- **(r) Scripts:**
  - `ensure_oidc_client.py` (§2.6);
  - `identity_reconcile.py`, daily: pages through `GET /admin/identities` (`Link` headers), reports identities with no account and accounts with no identity, and sets an identity `inactive` where the app says disabled. It doesn't touch `sv`, and it can't tell when a password changed: an admin `PUT` leaves `credentials.password.updated_at` at `0001-01-01T00:00:00Z` [verified-live]. Nothing in `deployment/` schedules jobs today, so add a systemd timer through Ansible, or a small loop container;
  - `demo_invite.py` switches to the provider, and `demo_seed.py:79-119` stops logging in by username.
- **(s) Email templates:** §3.5.

### 5.3 Frontend

- **`app/login/page.tsx`** has four modes:
  - `login_challenge` → open the Kratos browser login flow;
  - `flow` → render it (email and password, institution buttons later), and follow `422 redirect_browser_to`;
  - `error=` → show the message;
  - otherwise → navigate to `/api/auth/login?next=`.
- **Unchanged:** the 401 → `/login?next=` redirects and the `lib/auth.tsx` bootstrap.
- **`lib/auth.tsx`:** `logout` reads `{redirectTo}` and navigates there. Pending approval arrives as `/login?error=account_pending_approval`, not as a 403 (`auth.tsx:75-77` treats a 403 as a bootstrap failure).
- **New:**
  - `lib/ory.ts`: the `@ory/client-fetch` `FrontendApi`, `NEXT_PUBLIC_KRATOS_PUBLIC_URL` and `credentials: "include"`;
  - `components/ory/FlowForm.tsx`: a UI-node renderer for inputs, CSRF, OIDC buttons, and message IDs mapped through `error-codes.ts`;
  - app pages `/forgot-password`, `/password/[token]` and `/account/security` (§3.6), on the generated API client;
  - a Kratos error page. `src/app/error.tsx` is Next's error boundary; if the route can't be `/error`, change both Ory configs (§5.1).
- **Account forms:**
  - add an email field (with the public-provider warning and placeholder help from §3.2);
  - keep the password field, with a "send invite instead" option for health workers;
  - the username field goes;
  - the roster searches and sorts by email as well as name (`accounts-surface.tsx:130,195`).
- **Setup wizard** (`app/setup/page.tsx`): the sys-admin stage takes an email (`:266-376`), and the stage that creates admin and health worker accounts uses emails instead of usernames (`:537-640`).
- **Sys-admin self-service** (`self-account-form.tsx:35`): the password section becomes a link to `/account/security`, and an email field is added.
- **Doctor screens:**
  - the onboarding form and the legacy create form (`doctor-form.tsx:46,317-321`) drop the username field;
  - `doctor-onboarding/[token]` keeps the rotation panel.
- **Topbar:** an "Account security" link to `/account/security`.
- **Login page:** a "Forgot password?" link to `/forgot-password`.
- **Copy and error codes:**
  - remove `loginWhitespaceHint` (`credentials.ts:111`);
  - `error-codes.ts:7` says "Incorrect username or password"; it should say email;
  - add the new codes: `session_revoked`, `email_taken`, `account_pending_approval`, `password_too_long`, and the Kratos message IDs.
- **Also:** regenerate the Kubb client and update the Storybook MSW mocks, both the auth and setup mocks (`frontend/src/stories/scenario.ts:182-255`) and the account mocks (`:733-748`), plus the journey and public stories.

### 5.4 Tests

- **Backend unit suite (~378 tests).** Twenty files log in through `POST /auth/login`, and `conftest.py` seeds `Account` rows with `hash_password`.
  - Add a `login_as(client, username)` fixture that mints `create_token(username, role, sv)` and sets the `session` and `csrf_token` cookies. Per-role client fixtures use it.
  - Add a `fake_identity` provider override, applied after the `client` fixture reload. Account fixtures set `email` and `kratos_identity_id=uuid4()`.
  - **Rewrite:** `test_setup_flow`, `test_sysadmin_account_management`, `test_sysadmin_accounts`, `test_credential_policy_api`, `test_credential_policy_doctor_paths`, `test_doctor_onboarding_api`, `test_doctor_onboarding_status`, `test_doctor_invite_by_email`, `test_doctor_invites_service`, `test_doctor_management`, `test_doctor_esignature_registration`, `test_doctor_setup_and_capture`, `test_account_role_matrix`, and the credentials parity tests (`NewEmail`).
  - **Delete:** `test_security_verify_password.py`, which pins the bcrypt 4.x truncation fallback in `verify_password`.
  - **New**, with a fake Hydra over `httpx.MockTransport` and a locally generated RSA JWKS:
    - `test_oidc_callback.py`: `state`, `nonce`, `iss`, `aud` and `exp` checks; an unknown `sub`; the gates; success with `sv` and an `exp` capped by `auth_time`; an open-redirect `next`;
    - `test_session_revocation.py`, `test_consent_logout.py`, `test_identity_ory.py`;
    - `test_password_links.py`: single use under two concurrent submits, expiry, older links revoked when a new one is issued or the email changes, placeholder and disabled accounts refused, and `sv++` plus ended Kratos sessions after use;
    - `test_change_password.py`: a wrong current password → 400 and counted; the limit; a right one → `sv++`, other sessions end, this cookie is re-minted;
    - `test_auth_token_errors.py`: tampered or expired cookies, a missing `sv`, and a setup JWT used as a session → 401;
    - `test_safe_next.py`: `//evil`, `/\evil`, control characters, absolute URLs;
    - `test_recovery_throttle.py`: per-address and per-IP limits, placeholder addresses refused with the normal response;
    - a reject → reapply test with the same email;
    - a capture-session delete test → 409.
- **Contract CI job against the real stack** (`db kratos hydra api`):
  - `tests/contract/test_ory_flow.py` drives `/auth/login` → Hydra → Kratos → consent → callback with an httpx cookie jar.
  - It also covers a password set through a link (read from the app's captured mail) and then used to sign in, a password change ending another session, a disable revoking access, and logout ending the Kratos session.
  - `ory/smoke.py` already does most of this without the app.
  - Start Kratos and Hydra with `docker compose`, not GitHub service containers, because service containers can't override the command.
- **Playwright end-to-end** (new; there's no frontend test runner today), with docker compose:
  - login per role, and logout;
  - a disabled user being kicked out mid-session;
  - forgot password → link → new password → sign in;
  - a password change revoking another browser's session;
  - new-doctor invite → onboarding → pending → approve → login;
  - admin "send setup link";
  - the first-run wizard ending signed in;
  - a cross-origin POST being rejected;
  - the SSO cases in §9.4.

---

## 6. Phases, estimate and risks

| Phase | Scope | Person-days |
|---|---|---|
| 0 | **Done** (#212). Dev compose stack, smoke test, and the spikes in Appendix C: sub-paths, the allowlist and the cross-site block behind Caddy, a pinned rate-limited Caddy build, the admin network, the recovery takeover and the design that replaces Kratos recovery (D28), webhook failure, cookies through the Next rewrite, and the flow renderer. | 2–3 |
| 1 | **Done** (#211, PR #213). Groundwork with no Ory dependency, shipped to production on its own: `session_version`, the `typ` claim and the `current_user` check; `sv++` at every revoking site (disable, reset, delete, reject, deactivate, purge); `post_login_gate` with D4; logout without `current_user`; `login_as`; Alembic `0019`; the Appendix B bugs. | 3–4 |
| 2 | The switch, released as one unit (§7.2): `accounts.email` and the identity service; OIDC endpoints with `safe_next`; consent and logout handlers; password links, forgot password and the change-password page; `auth_events`; the login and error pages; account, setup and doctor screens with emails and derived usernames; the invite option; email templates; the daily drift check; client bootstrap; deleting the local login and `accounts.password`; Alembic `0020`. | 11–15 |
| 3 | Prod infrastructure: secrets delivery, backups (app → kratos → hydra), Caddy route allowlists and rate limits (a custom Caddy image built and pinned in CI), prod compose and Ansible for Ory (the `ory_admin` network, separate DB roles, no `--dev`), and `uvicorn` trusting Caddy's forwarded client IP. | 7–11 |
| 4 | CI contract job, Playwright, cutover runbook and comms. | 4–6 |
| **Core total** | | **27–39** |
| SSO-1 | OIDC providers in Kratos OSS: institutions registry and admin UI, discovery and picker, linking from settings, `sso_required` check, mock IdP in CI, onboarding runbook. | 5–8 |

**Main risks**
1. **VM replacement and data loss** when secrets are added (§8.3). Highest severity.
2. **OSS security-patch lag** across Kratos and Hydra, for a health system. Accepted (D1); reduced by a narrow public surface and advisory watching (§8.5).
3. **Kratos and the app DB drifting apart.** Mitigated by the order of operations (§3.4), the daily drift check, and `sv` failing closed.
4. **Account takeover through invites or reset links sent to the wrong address,** because nothing is verified (§3.2). The links themselves can't be guessed and work once. Kratos recovery, where Phase 0 found a takeover, is off (D28).
5. **Everyone starts over at cutover:** admins recreate accounts, doctors are re-invited, and staff learn to sign in with an email. Plan the comms and the admins' time.
6. **Ory availability becomes login availability.** Existing app sessions keep working while Kratos or Hydra is down, and `api` starts without them (§2.6). New logins, and admin actions that write to Kratos, wait.
7. **No per-account login lockout** in Kratos OSS; per-IP limits only (§3.7).
8. **Memory on a 2 GB VM** that already runs LiveKit, now with two more Go services [inferred].
9. **i18n** of Kratos login messages and the app's password mail for Sinhala and Tamil.
10. **One password policy, the app's.** Kratos's own checks don't run on admin-API writes (§4, row 2).

---

## 7. Cutover

**Hard cutover (decided 2026-11-25).** No accounts, passwords or sessions carry over, and nothing is imported into Kratos. There is no dual-write, no auth flag and no fallback to the old login: the release that switches to Ory deletes it.

### 7.1 Starting up

- **Production must be empty at cutover, and the runbook checks it.** It is pre-launch today (#121), but cutover is weeks away. If real rows exist by then:
  - the first-run wizard won't run on an initialized system, and `accounts_one_sysadmin_idx` allows only one sys-admin;
  - the `NO ACTION` foreign keys in §7.3 stop old accounts that created clinical rows from being deleted.
  - So decide before the window: either the data is disposable and the runbook resets the database to a fresh schema, or the hard cutover, decided for an empty system, needs revisiting.
- **Old app cookies can't come back.** Recreated accounts start at a random `session_version` (Phase 1), so a token minted before cutover can't match a new account with the same derived username. Rotating `JWT_SECRET` at cutover would also end them, once §8.3 makes rotating a secret safe.
- The first-run wizard creates the sys-admin, with a Kratos identity.
- Accounts are recreated through the normal flows: the sys-admin creates admins, admins create health workers, and doctors are invited again.

### 7.2 Building and releasing it

- **Phase 1 ships to production on its own.** It doesn't touch Ory.
- **Phase 2 lands on an integration branch** (`feature/ory-auth`), with one PR per issue targeting it. It merges to `main` only once Phase 3 is live and the Phase 4 runbook is ready: the merge itself ships nothing, but every deploy after it is the cutover.
  - `main` then stays deployable for hotfixes in the meantime.
  - Deploys are manual (`deploy.yml` is `workflow_dispatch`), so nothing ships by accident either way.
- **Cutover day:**
  1. §3.7's throttling and the Phase 3 infrastructure are live.
  2. Deploy in a maintenance window.
  3. Run the first-run wizard.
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
- **Then redeploy the previous image** (the `image_tag` input of `.github/workflows/deploy.yml`). Its entrypoint runs `alembic upgrade head`, so it only starts on a database at a revision it knows: restore first, or run `alembic downgrade` from the new image. This holds for every release with a migration, Phase 1's `0019` included.
- Anything created after cutover is lost, so decide within the maintenance window.

---

## 8. Operations

### 8.1 Containers

As in `docker-compose.yml`, with exact tags pinned:
- **`ory-db-init`:** creates the `kratos` and `hydra` databases if missing.
- **`kratos-migrate` and `hydra-migrate`:** `migrate sql --read-from-env --yes`. Dev runs them on every `up`. Prod runs them only from the upgrade runbook, after a backup (a `migrate` profile or an Ansible step), never on a plain `up`.
- **`kratos`:** `serve`, with no courier. **`hydra`:** `serve all`. Both have health checks on the public port's `/health/ready`.
- **Prod differs from dev:**
  - no `--dev` flag; Ory's production guide says not to run it;
  - no published admin ports; admin listeners bound to the `ory_admin` network, which Caddy, the frontend and LiveKit don't join (§2.7, verified in Phase 0);
  - `api` doesn't depend on them (§2.6); a one-shot `hydra-client` job registers the OIDC client.

### 8.2 Database

- **Separate `kratos` and `hydra` databases** in the app's Postgres 16.
  - Dev uses the app's role.
  - **Prod gives each its own role, and the app's role stops being a superuser.** With one shared role, an SQL injection in the app would reach the Kratos password hashes. Today prod's `DATABASE_URL` uses `POSTGRES_USER` (`deployment/locals.tf:12`), which the postgres image makes a superuser, and a superuser reads every database. So Phase 3 also gives the app a non-superuser role that owns only the app database, and leaves the superuser to maintenance and backups.
  - `sslmode=disable` is acceptable only because Postgres and the Ory services share one host and compose network.
- **Prod database creation:** the data directory already exists, so `docker-entrypoint-initdb.d` won't run. Use an idempotent Ansible task, or the same `ory-db-init` job.

### 8.3 Secrets: fix this first

- **What's needed:**
  - Kratos `secrets.cookie`, `secrets.cipher` (exactly 32 characters) and `secrets.default`;
  - Hydra `secrets.system`;
  - the OIDC client secret (shared by `api` and the bootstrap script);
  - database passwords.
- **The problem:**
  - Every secret flows `locals.tf` → `vault.tf` → `user_data`, and `deployment/vm.tf` notes that changing a secret **replaces the VM (ForceNew)**.
  - Postgres lives on that VM's local disk, and `main` has **no backups** (issue #121; the nightly backup is unmerged on `origin/feat/nightly-database-backup`).
- **What to do first:**
  - merge the backups;
  - deliver new secrets through Ansible, and/or add `lifecycle { ignore_changes = [user_data] }`;
  - render `kratos.yml` and `hydra.yml` from Ansible templates (mode 0600), like `env.j2`.
- **Files the playbook must also ship:** it copies only `.env`, the Caddyfile and compose today (`playbook.yml:131-147`). Add `identity.schema.json` and the new `env.j2` and `locals.tf` entries.

### 8.4 Backups

- Dump the app DB, then `kratos`, then `hydra`, and restore them together.
- **A dump is only useful with the secrets it was made under.** Hydra encrypts its signing keys and client secrets with `secrets.system`, and Kratos encrypts with `secrets.cipher`. Keep the secrets in the vault for as long as the dumps, and rotate them only the documented way, keeping the old secret as a fallback.
- Restore-test on a scratch VM before cutover and after every Ory upgrade.

### 8.5 Upgrades, footprint and rate limiting

- **Versions** are calendar-based `YY.Q.N` ([docs](https://www.ory.com/docs/oss/upgrading)). Kratos, Hydra, Keto and Elements are Apache-2.0.
- **Patch cadence:** OSS ships twice a year from 2027, with fixes only at the next release unless you buy the Continuous Security License ([docs](https://www.ory.com/docs/oss/commitment)). We run OSS only (D1), so:
  - **Expose only the paths the browser uses.** Caddy proxies an allowlist and returns 404 for everything else, so an unpatched bug in an unused endpoint isn't reachable. The list below carried the whole smoke test in Phase 0, and `ory/spikes/subpath/probe.py` checks that 29 other paths and 16 path tricks get a 404 [verified-live]. Playwright keeps it honest. The exact Caddyfile is `ory/spikes/subpath/Caddyfile`.
    - Kratos, exact paths: `/self-service/login/browser`, `/self-service/login/flows`, `/self-service/login` and `/self-service/errors`; later `/self-service/methods/oidc/callback/…` for SSO.
    - Hydra, exact paths: `/oauth2/auth` and `/oauth2/sessions/logout`.
    - Writes to them must come from the app's own pages (§2.5).
    - **Not public** (404 verified): every recovery and settings path (D28), registration, verification, every `/api` flow, `/sessions/whoami`, Kratos's own logout, Hydra's token, JWKS, discovery, userinfo, revocation and dynamic registration. `api` reaches what it needs over the internal network.
  - **Watch for advisories.** Someone named watches releases and security advisories on `ory/kratos` and `ory/hydra`, and runs the upgrade runbook when a release lands.
  - **Revisit D1** if an advisory for an exposed endpoint has no OSS fix, or an institution's contract requires patch timelines. Buying the licence or moving to Ory Network (§8.6) keeps the BFF design [inferred].
- **Upgrade runbook:** back up, pull, migrate, restart. Rehearse on a restored dump, since there's no staging environment.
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
- **The app** writes an `auth_events` row (Phase 2, Alembic `0020`) for: sign-in through the callback (with `amr`), refusals at the gate, sign-out, every `sv++` with its reason and actor, every password set and by whom, disable and enable, deletes, password links (issued, used, refused) and failed current-password checks. Proposed retention: a year. No policy exists yet.
- **Kratos** logs login failures in its JSON logs [inferred: check which fields identify the account], and **Caddy** logs every 429. Ship both to the host's journal through the compose logging driver, size-capped, for about 90 days.
- **Not covered:** a per-account history of failed logins inside the app. Add it only if an incident calls for it.

---

## 9. Institutional SSO

### 9.1 Facts

- **Kratos OIDC providers are static config entries** under `selfservice.methods.oidc.config.providers[]`.
  - Fields include `id`, `provider` (`generic`, `microsoft` with `microsoft_tenant`, `google`, …), `issuer_url`, `client_id`/`client_secret`, `mapper_url`, `claims_source` and `pkce` [src].
  - The callback is `<public base_url>/self-service/methods/oidc/callback/<provider-id>`.
  - Whether a new provider takes effect without a restart is **unverified**.
- **Organizations don't work in OSS.** `organization_id` on a provider and automatic account linking by email (`account_linking_mode: automatic`) are "only effective in the Ory Network" [src]. Organizations need Ory Network or the OEL ([docs](https://www.ory.com/docs/kratos/organizations), [OEL](https://www.ory.com/docs/oel/getting-started)).
- **Kratos OSS has no SAML.** Its `saml` package contains only API model types [src].

### 9.2 Scope: OIDC only

SSO uses Kratos OSS's OIDC providers. **SAML is not supported** (D15).
- An institution whose identity provider speaks only SAML can't use SSO. Its staff sign in with email and password like everyone else.
- Entra ID, Google Workspace, Okta and AD FS all offer OIDC [inferred]. Academic federations such as eduGAIN are SAML-based, so institutions that only federate that way are out.
- Ruled out with SAML: Ory Polis as a SAML bridge, the Ory Enterprise License, and Ory Network organizations.
- **Onboarding an institution:** register an app in its IdP, add a provider entry and secret to `kratos.yml`, redeploy, and add an app `institutions` row. Multi-tenant `microsoft` (`microsoft_tenant: organizations`) and `google` providers can serve many tenants without per-institution Kratos changes [inferred] (D20).
- **Cost:** no licence and no extra containers. Effort 5–8 person-days (SSO-1).

### 9.3 Linking and provisioning

- **With registration disabled, an unlinked SSO login fails** with `ErrRegistrationDisabled` and lands on the error page [src]. The page must explain: "Your institution account isn't linked yet. Sign in with your email and password, then link it under Account security, or ask your administrator."
- **Ways to link:**
  - the user links from the settings flow, which needs a privileged session. **But serving the settings flow again would also let users change their password there, outside the app (D28),** so it needs a webhook back, with the failure modes in Appendix C, or a way to allow only the `oidc` method;
  - an admin pre-sets `credentials.oidc.config.providers[{provider, subject}]`, which works only when the subject is predictable (for Entra, use `oid`);
  - automatic linking by email is **not available in OSS** (§9.1).
- **No just-in-time provisioning.** It would create new identities instead of linking the admin-created ones, and bypass the profile and approval flow.
- **Passwords:** keep one as break-glass by default. Per-institution SSO-only accounts are D16.
- **Enforcement:** the ID token's `amr` carries `password` or `oidc`. Enforce `institutions.sso_required` in the callback.
- **Roles stay in the app.** Institutional IdP claims, such as Entra groups, are never trusted for HapuTele authorization.

### 9.4 Plan changes for SSO

- **Identity schema:** unchanged.
- **App DB:** a new `institutions` table (`id, name, slug, email_domains, kratos_provider_ids, sso_required`) and `accounts.institution_id`, in Alembic `0021`.
- **Discovery:**
  - `GET /auth/sso/discover?email=`;
  - `/login` shows "Continue with <institution>", which submits `method=oidc`, `provider=<id>` and `upstream_parameters.login_hint`;
  - a searchable picker as fallback.
  - Kratos OSS `identifier_first` is experimental, and domain routing is Network/OEL only.
- **Secrets:** per-institution OIDC client secrets in `kratos.yml` through sops. Kratos `secrets.cipher` also encrypts stored upstream tokens.
- **Tests:** a mock OIDC IdP in CI, such as `navikt/mock-oauth2-server` or a second Hydra. Cover:
  - link (D17), then SSO login, then the callback with `amr=oidc`;
  - an unlinked SSO login landing on the error page;
  - an `sso_required` institution rejecting password login.

---

## 10. Decisions

**Decided**
- Adopt Kratos + Hydra, self-hosted; Keto not adopted. PR #170 (in-house doctor recovery) closed in favour of this; D28 would bring recovery back into the app, on the existing rotation-link pattern rather than #170's code.
- The app integrates as a confidential OIDC client and keeps its own JWT session cookie (§2).
- Kratos and Hydra get separate databases in the app's Postgres.
- **D3:** `username` stays the app's internal key.
- **Login is by email** (2026-11-23).
- **Hard cutover, with no account or data migration** (2026-11-25).
- **D24:** placeholder addresses for staff with no mailbox use `haputele.local` (2026-11-25).
- **D7, D8, D21:** every account requires an email, never verified, and it needn't be a working mailbox (2026-11-25). Self-service recovery works wherever the mailbox is real; admins can always set passwords.
- **D13:** throttling login and password requests is required before cutover (§3.7). Per-IP login limits at Caddy are verified (Appendix C); the app limits its own password requests.
- **D1:** run free OSS Ory only, with no Continuous Security License or OEL (2026-12-07). The patch lag is accepted and reduced as §8.5 describes.
- **D15:** SAML is not supported; institutional SSO is OIDC only (2026-12-07, §9.2).
- **D19:** Kratos and Hydra are served on sub-paths of the app's origin. The recommendation was conditional on the Phase 0 spike, which passed (2026-12-07, §2.7).

**Open** (the recommended default applies unless changed)

| ID | Question | Recommended |
|---|---|---|
| D4 | Block deactivated doctors (`Doctor.active = false`) at login and per request | Yes |
| D5 | Check pending approval in the callback only; later status changes revoke through `sv` | Yes |
| D6 | The app creates the Kratos identity during onboarding | Yes |
| D9 | App JWT capped at 8h by `auth_time`; no refresh tokens; no `prompt=none` | Yes |
| D10 | Custom UI on `@ory/client-fetch` or Ory Elements | Custom: only login is rendered, with four node kinds (§3.6) |
| D11 | MFA | Later. Kratos sets up TOTP in the settings flow, so MFA reopens D28 |
| D14 | First-run setup keeps minting the app cookie directly | Yes |
| D16 | Per-institution SSO-only accounts, or keep a password as break-glass | Keep a password |
| D17 | User links SSO in settings, or an admin pre-sets the subject | Decide in SSO-1: linking in settings reopens D28 (§9.3) |
| D18 | Hydra consent and logout go straight to backend endpoints, or through frontend pages | Backend endpoints |
| D20 | Multi-tenant Entra/Google providers gated by the institution allowlist, or per-institution registrations | Decide in SSO-1 |
| D22 | Keep `doctor.email` as the profile and audit copy, written together with `accounts.email`, or merge it away | Keep, in lockstep; rejected doctors' tombstones need it |
| D23 | Derive new usernames from the email, or keep asking for one | Derive |
| D25 | Invites: lifetime, and which roles may be invited | 24h; health workers only (doctors keep their own invite flows); admins get admin-set passwords |
| D26 | Guarantee of `sv++` after a password change | Settled by D28: every change goes through the app, which bumps `sv` itself |
| D27 | Force a password change at the next login after an admin sets one | Yes: an `accounts.must_change_password` flag; the callback sends the user to `/account/security` first |
| D28 | Turn off Kratos recovery, codes and settings, and let the app own invites, reset links and password changes, writing passwords through the admin API (§3.3) | Yes. Kratos recovery can't be made safe: an expired admin flow becomes a takeover of any account, even with recovery disabled, and only turning off the code method stops it (Appendix C). It also removes the webhook, the reconcile guarantee (D26), Kratos mail and Mailpit. Costs: the app keeps its own link and password pages (the doctor rotation flow already is one), Kratos's password checks no longer apply (§4, row 2), and SSO linking and MFA reopen it (D11, D17) |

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
- **Recovery is off** (D28): self-service recovery answers 400, and the admin API issues no codes.
- **Logout:** Hydra redirects to the logout handler even with `skip_logout_consent: true`. Accepting it ends at `post_logout_redirect_uri`, and the Kratos session is revoked.
- **Invites:** a password-less identity gets its first password through `PUT /admin/identities/{id}`, and the invitee signs in with it. `DELETE /admin/identities/{id}/sessions` then ends the session.
- **Admin-set passwords:** an identity with an admin-set password can be reset through `PUT /admin/identities/{id}`. Afterwards the old password fails and the new one works. The test uses a `haputele.local` placeholder address (D24).
- **The current-password check:** an API login flow on the public port, server to server, answers 400 for the old password and 200 with a session for the right one, and `DELETE /admin/sessions/{id}` ends that session.
- **Config finding:** `oauth2_provider.override_return_to` requires Hydra's public URL in `selfservice.allowed_return_urls`.

**From the security review**, on the same stack:
- **Recovery brute force** (moot since D28): a flow dies after 5 wrong codes, but new flows are unlimited. One client managed about 130 guesses a second, which is about 2 hours on average for a 6-digit code.
- **No login lockout:** 60 wrong passwords in a row all got a plain 400, at about 3.6 a second.
- **A disabled identity** gets the generic 400 for a wrong password, but a 401 with no message for the right one.
- **The Kratos admin API accepts password `"a"`.**
- **Return-to checks:** `allowed_return_urls` rejects `evil.example`, `localhost:3000.evil.example`, `localhost:3000@evil.example` and `//evil.example`.
- **Hydra is locked down:** dynamic client registration is off (`/oauth2/register` returns 404), and its admin paths aren't served on the public port.
- **Hydra keeps no login sessions** for Kratos-driven logins: `hydra_oauth2_authentication_session` stays empty.
- **Disabling works:** once an identity is `inactive`, `whoami` returns 401, and its revoked sessions don't continue a login.
- **JSON clients** that start a login while a Kratos session exists get 400 "valid session detected".

**App-side check:** the app's `EmailStr` (`pydantic` 2.14.4, `email-validator` 2.4.0) rejects `…@haputele.invalid` and `…@haputele.local` as special-use names, and accepts an ordinary domain. Removing `local` from `email_validator.SPECIAL_USE_DOMAIN_NAMES` admits every `.local` address, not just ours.

## Appendix B. Bugs fixed in Phase 1 (#213)

- **`deps.py` used `jwt.ExpiredSignatureError` and `jwt.PyJWTError` without importing `jwt`.** The import was dropped in `bbe7cda`.
  - Any expired, tampered or wrong-secret cookie raised a `NameError`, so the client got a 500 instead of a 401.
  - The frontend then showed its retry screen instead of sending the user to `/login`.
- **`routers/accounts.py` `_account_is_referenced` missed `capture_sessions.created_by`.** That foreign key has no `ON DELETE`, so it blocks the delete (`0015_capture_sessions.py:44`), and deleting an account that created a capture session returned 500 instead of 409 `account_in_use`.
- **Login didn't check `Doctor.active`, and sessions couldn't be revoked.** `post_login_gate` (D4) fixed the first, and `sv` the second.

## Appendix C. Phase 0 spikes (#212)

On Kratos and Hydra v26.2.0, 2026-12-07, with the recovery, cross-site, admin-network and current-password checks added on 2026-12-08 after the review of #214. The stack runs as its own compose project with its own volumes, so the dev stack's data is untouched. It publishes the same host ports, so stop the dev stack's Ory services first.

```sh
export POSTGRES_PORT=55432
LOGIN_EVENTS=5 docker compose -p haputele-spike --profile ory -f docker-compose.yml \
  -f ory/spikes/subpath/compose.yml up -d kratos hydra caddy mailpit
python3 ory/spikes/subpath/probe.py            # allowlist, path tricks, cross-site writes, rate limit
python3 ory/spikes/recovery/run.py off         # also `on` and `recovery-off`: see its docstring
docker compose -p haputele-spike --profile ory -f docker-compose.yml -f ory/spikes/subpath/compose.yml \
  -f ory/spikes/admin-network/compose.yml up -d kratos hydra caddy kratos-admin-relay hydra-admin-relay
sh ory/spikes/admin-network/check.sh
KRATOS_PUBLIC=http://localhost:8080/.ory/kratos/public KRATOS_BACKCHANNEL=http://localhost:4433 \
HYDRA_PUBLIC=http://localhost:8080/.ory/hydra HYDRA_BACKCHANNEL=http://localhost:4444 \
  python3 ory/smoke.py
docker compose -p haputele-spike --profile ory -f docker-compose.yml -f ory/spikes/subpath/compose.yml \
  -f ory/spikes/admin-network/compose.yml down -v
```

| Question | Result | Changed in the plan |
|---|---|---|
| Can Kratos and Hydra live on sub-paths of one origin? (D19) | Yes. The full smoke test passes through Caddy with sub-path base URL and issuer. | §2.7; D19 decided |
| Which public paths does a browser need? (D1) | 4 Kratos paths and 2 Hydra paths carry login, consent and logout. `probe.py`: 29 other paths, the recovery and settings flows among them, and 16 path tricks (`..`, encoded slashes, `//`, case, `;`, NUL) get a 404 or 400. | §8.5 allowlist |
| Can Caddy refuse cross-site writes? | Yes: a login POST with `Sec-Fetch-Site: cross-site` or `same-site`, or a foreign `Origin`, gets a 404; a same-origin one reaches Kratos. | §2.5 |
| Can Caddy rate-limit the login POST? (§3.7) | Yes, with `caddy-ratelimit` v0.1.0 built into Caddy 2.10.2: 429 plus `Retry-After` past the limit, GETs unaffected. The limit runs before routing, so refused requests count too. | §3.7; Phase 3 builds the image |
| Can the admin APIs be reachable from `api`, Kratos and Hydra but not from Caddy? (§2.7) | Yes, with an internal `ory_admin` network, fixed addresses, `serve.admin.host` and aliases. From Caddy, neither admin API answers by name, alias or address; the smoke test passes through Caddy with the admin APIs reached only over `ory_admin`. | §2.7, §8.1 |
| **Is Kratos recovery safe on the public side?** (D28) | **No.** An admin recovery code issued for one account, left to expire, and then opened on the public `/self-service/recovery?flow=…` (GET or POST) makes Kratos answer 303 with a fresh browser flow. That flow accepts any address, mails a code to it, and the code signs the caller into that account. Reproduced directly and, with #197's allowlist, through Caddy. A live admin flow re-submitted with another address gets a 403. | Kratos recovery off; D28 |
| Does turning recovery off close it? | **No.** With `selfservice.flows.recovery.enabled: false` the expired flow still respawns. Fetching the new flow gives 400, but a POST to it with a `csrf_token` taken from a login flow (the token is per cookie, not per flow) still mails the victim a code. The admin API still issues codes, and they still work. Only `selfservice.methods.code.enabled: false` stops it: then the admin API answers 404 and nothing respawns. | Recovery and the code method off |
| Can the app replace recovery with the admin API? (D28) | Yes. `PUT /admin/identities/{id}` sets a first or new password, and the user signs in with it through Caddy. Changing the password leaves existing sessions alive; `DELETE /admin/identities/{id}/sessions` ends them (204; `whoami` then 401). The PUT doesn't move `credentials.password.updated_at`, which stays `0001-01-01T00:00:00Z`, and skips Kratos's password policy. | §3.3, §3.4, §5.2(g), (r) |
| Can the app check a current password without the settings flow? | Yes: an API login flow on Kratos's public port, server to server, gives 400 for a wrong password, 200 and a session for the right one, and 401 for an inactive identity. `DELETE /admin/sessions/{id}` ends that session. | §3.3, §5.2(g) |
| What happens when the password webhook fails? (D26) | Synchronous: password saved, but other sessions survive, the user sees the internal URL, and recovery fails outright. Asynchronous after `revoke_active_sessions`: the user always succeeds and the revocation runs; the review of #214 saw the webhook tried 3 times in about 3 seconds, then dropped. **Superseded by D28:** no webhooks. The spike is in `ory/spikes/webhook/` at `3f85aac`. | None now; kept for D11, D17 |
| Do the callback's redirect and cookies survive the dev rewrite? | Yes: 302/303, an external `Location` and four `Set-Cookie` headers pass through `next dev` unchanged. Production doesn't use the rewrite: Caddy proxies `/api` to FastAPI. Checked by hand. | §2.7 |
| What does a custom renderer need? (D10) | Four node kinds and flow or field messages; `@ory/client-fetch` 1.22.66 works once it sends `Accept: application/json`. Checked by hand. | §3.6 |

Files:
- `ory/spikes/subpath/`: the Caddyfile (allowlist, cross-site block, login rate limit), the compose override, and `probe.py`.
- `ory/spikes/caddy/Dockerfile`: Caddy 2.10.2 with `caddy-ratelimit` v0.1.0, both pinned.
- `ory/spikes/recovery/run.py`: the takeover in each Kratos configuration, and the admin-API replacement.
- `ory/spikes/admin-network/`: the `ory_admin` override and `check.sh`.
- `ory/smoke.py`'s public and back-channel URLs can be overridden, and it checks the design: recovery refused, passwords set through the admin API, sessions ended, and the current-password check.
