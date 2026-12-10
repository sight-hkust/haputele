# Runbook: onboarding an institution for SSO

Staff of an institution sign in with their institution's account through one Kratos OIDC provider per institution (plan §9, D20). This runbook adds one, and removes one. OIDC only: an institution whose identity provider speaks only SAML can't use SSO (D15).

Nothing here creates accounts. Staff keep the accounts an admin made, and their passwords (D16); they link their institution account to it themselves (D17).

**Pending** marks a step that depends on work not merged yet:
- **#251**: Caddy serving Kratos under `/.ory/kratos/public/`. Without it, no browser reaches Kratos in production at all.
- **#261** (SSO-1b): the Institutions screen and its "Require sign-in with the institution" setting.

## Before you start

- **Adding a secret must not replace the VM.** Until #234 (PR #243), every secret reaches the VM in its `user_data`, so changing one replaces the VM, and Postgres on its disk with it. Check #234 is on `main`:
  ```sh
  git fetch origin && git grep -n 'ignore_changes' origin/main -- deployment/vm.tf
  ```
  It must print a line with `ignore_changes = [user_data]`. If it prints nothing, stop.
- You can edit `secrets.yaml` with [sops](https://github.com/getsops/sops): you hold the age key for the recipient in its `sops:` block.
- **Pending (#251, #261):** both are merged and deployed.

## 1. Choose the provider id

One id per institution, e.g. `hku-med`: lowercase letters, digits and hyphens. It's in the redirect URI, in `secrets.yaml`, and in every link Kratos stores (`<id>:<subject>`). **Never change it, and never reuse it** for another institution, once anyone has linked.

## 2. Register HapuTele with the institution's IdP

Ask the institution's IT to register a web application (a confidential client using the authorization code flow) with:

- **Redirect URI**, exactly: `https://<domain>/.ory/kratos/public/self-service/methods/oidc/callback/<id>`. In production, `<domain>` is `haputele.sightprojects.app` (`domain` in `deployment/ansible/group_vars/all.yml`), so for `hku-med`:
  `https://haputele.sightprojects.app/.ory/kratos/public/self-service/methods/oidc/callback/hku-med`
- **Scopes:** `openid` and `email`; for Entra ID also `profile`. Kratos uses PKCE (S256) when the IdP advertises it.
- **Accounts:** only the institution's own. HapuTele trusts every account the client lets through.

They send back the **client id** and the **client secret**, and for a generic IdP its **issuer**.

**Which claim is the subject.** Kratos links an account to the subject the IdP returns, so it must never change for a person, and never be given to someone else:
- **Generic OIDC** (Okta, Keycloak, Google Workspace, AD FS, …): the ID token's `sub`. Check with IT that it's stable and not reassigned, unlike an email address.
- **Entra ID** (`provider: microsoft`): the ID token's `oid`, the person's object id in the tenant (the template sets `subject_source: oid`, which needs the `profile` scope). Unlike Entra's `sub`, it's the same for every app registered in the tenant, so registering HapuTele again doesn't orphan the links. It can't change after the first link: Kratos stores `<id>:<oid>`, so switching to `sub` would leave every linked account unable to sign in with SSO. Don't edit `subject_source` in the template.

**Entra ID** specifically (Microsoft Entra admin center, App registrations → New registration):
- Supported account types: **Accounts in this organizational directory only** (single tenant).
- Redirect URI: platform **Web**, the URI above.
- From Overview: the **Application (client) ID** is `client_id`; the **Directory (tenant) ID**, a GUID, is `microsoft_tenant`.
- Certificates & secrets → New client secret: the value is the client secret. It expires (24 months at most): note the date, and rotate it before then (after step 6).
- The issuer is the tenant's own, `https://login.microsoftonline.com/<tenant id>/v2.0`; Kratos derives it from `microsoft_tenant`. Never `organizations`, `common` or `consumers`, nor `9188040d-6c67-4c5b-b112-36a304b66dad`, the tenant id of `consumers` (D20): those let any tenant's accounts in, or personal ones, and the app can't tell them apart. The template refuses them.

**Generic:** `issuer_url` is the `issuer` in the IdP's `/.well-known/openid-configuration`, character for character, and must be `https://`.

**Google Workspace** has no issuer of its own: `https://accounts.google.com` is everyone's. Have the app registered with user type **Internal** (the OAuth consent screen), so only the Workspace's accounts get through; otherwise anyone's Google account could be linked, and "Require sign-in with the institution" means less (plan §9.2).

## 3. Add the client secret

In `secrets.yaml` at the repo root, under `kratos_oidc.<id>.client_secret`:

```sh
sops secrets.yaml
```
```yaml
kratos_oidc:
    hku-med:
        client_secret: <the client secret>
```

`deployment/locals.tf` puts every `kratos_oidc.<id>.client_secret` into the vault's `KRATOS_OIDC_CLIENT_SECRETS`, by id, and `deployment/ansible/templates/kratos.yml.j2` writes each provider's into `kratos.yml`.

## 4. Add the provider

Append to `kratos_oidc_providers` in `deployment/ansible/group_vars/all.yml`. Entra ID:

```yaml
kratos_oidc_providers:
  - id: hku-med
    label: HKU Medicine
    provider: microsoft
    microsoft_tenant: 8eaef023-2b34-4da1-9baa-8bc8c9d6a490
    client_id: 11111111-2222-3333-4444-555555555555
    scope: [openid, profile, email]
```

Any other OIDC IdP:

```yaml
  - id: clinic-a
    label: Clinic A
    provider: generic
    issuer_url: https://idp.clinic-a.example/realms/staff
    client_id: haputele
    scope: [openid, email]
```

`label` is shown as "Sign in with <label>". The template refuses an entry it can't use (a bad id, a multi-tenant or non-GUID tenant, an `http` issuer, a missing scope, no secret), and so does CI: `backend/tests/test_ory_prod_config.py` renders the committed list.

## 5. The Caddy route for the callback

> **TODO (follow-up to #251, pending):** Caddy must pass `/.ory/kratos/public/self-service/methods/oidc/callback/<id>` to Kratos for each provider. The IdP sends the browser there from its own site, with a GET. #251's production Caddyfile (`deployment/ansible/templates/Caddyfile.j2`) answers 404 for every `/.ory/` path not on its allowlist; a follow-up adds each provider's callback to it, from `kratos_oidc_providers`, once #251 lands. Until then the IdP's redirect ends on a 404. When it lands, this step becomes: nothing to do, the deploy adds the route.

## 6. Deploy

1. Open a PR into `main` with the changes to `secrets.yaml` and `group_vars/all.yml`, and merge it once CI passes.
2. Run the **Deployment** workflow (`.github/workflows/deploy.yml`) on `main` with `intent=plan`, from the Actions tab or:
   ```sh
   gh workflow run deploy.yml --ref main -f intent=plan
   ```
   The plan may change outputs, but **if it says `aws_lightsail_instance.debian_vm` must be replaced, stop** (see Before you start).
3. Run it again with `intent=apply`:
   ```sh
   gh workflow run deploy.yml --ref main -f intent=apply
   ```
   The playbook renders the new `kratos.yml`; its checksum changes, so `up` recreates Kratos with the provider. If the entry or its secret is wrong, the task **Render the Ory configs** fails before anything is restarted, and its error ends with the reason, after `kratos_oidc_providers:`.
4. Check that Kratos offers the provider, on the VM (`ssh admin@haputele.sightprojects.app`):
   ```sh
   cd /opt/haputele
   sudo docker compose --env-file .env -f docker-compose.prod.yml exec kratos \
     wget -q -O - http://127.0.0.1:4433/self-service/login/api \
     | python3 -c 'import json, sys; print([n["attributes"]["value"] for n in json.load(sys.stdin)["ui"]["nodes"] if n["group"] == "oidc"])'
   ```
   It prints the ids, e.g. `['hku-med']`. Kratos's log: `sudo journalctl CONTAINER_TAG=haputele-kratos-1 --since "15 min ago"`.

**Rotating the client secret** (Entra's expire): the institution adds a new one, you replace the value in `secrets.yaml` (step 3), deploy (step 6), and the institution then deletes the old one.

## 7. Create the institution in the app (pending #261)

As the sys-admin, on the **Institutions** screen: the name, the email domains its staff use, and the provider id from step 1 under its Kratos providers. Leave **Require sign-in with the institution** off.

`/login` offers the institution to anyone who types an email at one of those domains, and lists it under "Sign in with your institution", once Kratos lists the provider (step 6).

Then move its staff's accounts to the institution, before they link (step 8): moving an account unlinks its institution sign-in.

## 8. Staff link their accounts

Ask each person to sign in as usual, with email and password, open **Account security**, and press **Link <institution>** under their institution's name. They sign in at the institution, and come back to Account security, which says "<institution> linked.". From then on, "Continue with <institution>" on `/login` signs them in. It appears once they've typed their email, or they find the institution under "Sign in with your institution". Account security offers only their own institution, and nothing to someone in none; while the institution doesn't require its sign-in, they can unlink it there too.

An unlinked institution account can't sign in: Kratos refuses it with message 4000001 and creates nothing, and `/login` says it isn't linked yet.

Then have each person **sign in once with "Continue with <institution>"**. That first institution sign-in is what makes the link theirs in HapuTele (`sso_link_accepted` in `auth_events`; plan §9.3). Until it happens, whoever links first is trusted, so someone who knows the password could link their own institution account in the owner's place.

**To see who is ready** (#273), use the screens; they check what Kratos holds now against what HapuTele accepted, by the same rule as sign-in (plan §9.3):
- **Everyone at once:** on the **Institutions** screen, open the institution and tick **Require sign-in with the institution**, without saving. The form counts its people, e.g. "12 of 15 linked. 3 will need to link before they can sign in." It leaves out those who can't sign in anyway (disabled, or not set up yet) and says how many. It checks at most the first 1000 people, and says so if there are more, or if it couldn't check some ("Check again"). Press **Cancel** to leave the setting as it was.
- **One person:** their account panel (Accounts, or the doctor's page), under **Institution sign-in**:
  - **Linked:** they can sign in with the institution. It doesn't say whether they have yet: with the requirement on, someone who hasn't is asked to "Continue with <institution>", which makes the link theirs.
  - **Not linked yet:** nothing linked (never, or unlinked in Account security since). With the requirement on, they're sent to link (step 9); if they had a link before, only the same institution account is accepted.
  - **Needs a reset:** another institution account, two, or another institution's: with the requirement on, they get "Your institution sign-in has changed" until you reset it (below).
  - **Not set up yet:** they haven't used their setup code, so there's nothing to link yet. Once they have, they link as above.
  - **Couldn't check:** Kratos didn't answer. Try again in a moment.

**The first-use risk** stays after the requirement is on (step 9): for an account with no accepted link (never linked, reset, or moved), a password sign-in is sent to link ("Link your <institution> account to continue", then the password again), and whoever does that first, with the institution account they sign in with, is accepted. Someone with the password could always have done the same through Kratos directly; the page only makes it easy for the owner. So do this step before step 9, and keep passwords private.

## 9. Require sign-in with the institution (pending #261)

**Only once everyone at the institution has linked and signed in with the institution once** (step 8): from then on, its accounts can't sign in with a password, and an account with no link can't sign in at all. On the Institutions screen, turn on **Require sign-in with the institution**. The form warns before saving that everyone at the institution will be signed out: saving ends their sessions, so a password sign-in from before doesn't carry on.

An account then signs in only through SSO, only while every link it holds is to its own institution's providers, and only with links HapuTele accepted as theirs (plan §9.3). Its password stays, unused, for when the setting is turned off again (D16). A password sign-in ends on a page asking them to use "Continue with <institution>", and is recorded in `auth_events` as `sign_in_refused`, reason `sso_required`. A link HapuTele hasn't accepted (another person's, or a changed one) ends on "Your institution sign-in has changed. Ask your administrator to reset it.", reason `sso_link_unrecognised`. Either refusal ends only that sign-in, not the person's other sessions. If Kratos doesn't answer, these accounts can't sign in until it does. The sys-admin never belongs to an institution, so is never affected.

Someone whose sign-in holds no institution account now (they never linked, were reset or moved, or unlinked it in Account security before the requirement was on) gets "Link your <institution> account to continue" after their password instead, reason `sso_link_needed`; after an unlink, only the same institution account as before is accepted. Someone who linked but hasn't signed in with the institution yet gets the `sso_required` page, and "Continue with <institution>" accepts their link. Like the others, the `sso_link_needed` refusal ends that sign-in, so a shared computer is left signed in to nobody. Its **Link your account** button asks for their password once more ("Enter your password to link <institution>."), then opens Account security, which goes straight on to the institution's sign-in page to link (step 8); back from it, **Continue with <institution>** signs them in, to the page they were going to, and accepts the link. **They type their password twice**: the refused sign-in can't be kept for linking without leaving it signed in on that computer, and only the sign-in form can start a new one (HapuTele never handles passwords). If Kratos doesn't offer the institution's provider (step 6), nobody is sent to link: they get the `sso_required` page, and Account security says their institution account can't be linked right now. Account security offers no **Unlink** while the institution requires its sign-in; an admin resets it instead (below).

### Resetting someone's institution sign-in

When a person's institution account changed (a new account at the IdP), or a link isn't theirs: on their account panel (Accounts, or the doctor's page), **Reset institution sign-in**. It signs them out everywhere, removes every institution account linked to their sign-in and forgets the accepted one (`sso_links_reset` in `auth_events`); their password doesn't change. The next link they make is accepted on their first institution sign-in.

**If the link wasn't theirs**, someone else knew their password (that's how a link is added). Reset their password too (**Reset password** on the same panel), and the setup code goes to them. Do it before they link again: until a new link is accepted, whoever knows the password can link first (step 8, the first-use risk).

Moving someone to another institution, or to none, unlinks their institution sign-in the same way (the form says so before saving): they link the new institution's account and sign in with it once. Moving them into an institution that requires its own sign-in also signs them out.

After a reset or a move, they link again themselves, with the requirement on or off: they sign in with their password, and where the institution requires its sign-in that ends on "Link your <institution> account to continue". **Link your account** asks for their password again and takes them to Account security to link, then **Continue with <institution>** signs them in and makes the link theirs (step 9). Nobody needs to turn the requirement off.

## Removing an institution

1. **Turn off "Require sign-in with the institution"** on the Institutions screen (pending #261), so its staff can sign in with their passwords. Anyone who doesn't know theirs gets a setup code from an admin.
2. Move its accounts to another institution, or none, and remove the institution (pending #261).
3. In one PR into `main`, remove its entry from `kratos_oidc_providers` in `deployment/ansible/group_vars/all.yml` and its `kratos_oidc.<id>` key from `secrets.yaml` (`sops secrets.yaml`). A secret without an entry is harmless; an entry without a secret fails the deploy.
4. Deploy as in step 6 (`intent=plan`, then `intent=apply`). Kratos is recreated without the provider, and `/login` and Account security stop offering it.
5. **Pending (follow-up to #251):** the provider's callback leaves Caddy's allowlist (step 5); once the route comes from `kratos_oidc_providers`, the deploy does it.
6. Ask the institution to delete HapuTele's app registration.

The identities keep their `<id>:<subject>` links. They do nothing while no provider has that id, which is why an id is never reused.
