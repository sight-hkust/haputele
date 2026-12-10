# Runbook: cutting production over to Ory

The steps to switch production from the app's own login to Kratos and Hydra. The design is in [`docs/ory-auth-migration.md`](../ory-auth-migration.md) §7 (cutover) and §3.8 (first-run setup). Upgrading Kratos and Hydra later is [`ory-upgrade.md`](ory-upgrade.md). What to tell people is [`ory-cutover-comms.md`](ory-cutover-comms.md).

**Hard cutover.** No accounts, passwords or sessions carry over. After the deploy, the sys-admin claims the system with the setup token, and everyone else gets a new account (plan §7, §6 risk 5).

## Who does what

- **Owner:** approves the window, merges to `main`, and makes every decision marked **Decide** below.
- **Operator:** runs the Deployment workflow and the commands on the VM. Their SSH key must be in `operator_authorized_keys` (`deployment/ansible/group_vars/all.yml`).
- **Sys-admin:** claims the system in the setup wizard and creates the admins.
- **Admins:** create health workers and invite doctors.

## Decision points

| Decision | Who | When |
|---|---|---|
| Phase 4's tests (#253, #254) must pass before cutover, or not | Owner | Before merging to `main` (step 1.6) |
| Production is empty; if not, reset it or stop | Owner | Before the window (step 1.4) |
| Who the sys-admin is, and their sign-in email | Owner | Before the window (step 1.7) |
| Stop if the plan shows anything but the expected changes | Owner | Steps 1.2 and 1.6 |
| Roll back | Owner | Before the window ends (section 3) |

## Placeholders

- `<domain>`: the site's hostname, Terraform's `domain` (`deployment/variables.tf`, default `haputele.sightprojects.app`). Check it's the live one; this runbook can't.
- `<release>`: the release this cutover ships, in the `YYMM.MINOR.PATCH` form (`docs/DEVELOPMENT.md` §5), for example `2612.0.0`. Its git tag is `v<release>`.
- `<previous>`: the release production runs now (`deployment/terraform.tfvars` on `main` before the cutover, `2611.0.0` today).
- `<stamp>`: a folder name for a backup, made by the commands below.

## Commands on the VM

Sign in as `admin` and work in `/opt/haputele`. The `dc` function is the `docker compose` command the playbook runs; every `dc` command below assumes it.

```sh
ssh admin@<domain>
cd /opt/haputele
dc() { sudo docker compose --env-file .env -f docker-compose.prod.yml "$@"; }
```

---

## 1. Before the window

### 1.1 The prerequisites are merged and applied

These must be live in production before the cutover. Each is a PR; the owner merges it.

1. **#243, secrets without replacing the VM (issue #234), into `main`.** Apply it from `main` (Deployment, intent `apply`). Its plan must show no change to `aws_lightsail_instance.debian_vm`. Afterwards the VM no longer holds the vault:
   ```sh
   sudo test -e /etc/haputele/vault.yml && echo "still there" || echo "gone"
   ```
   Expect `gone`.
2. **#245, Caddy with the rate-limit module (issue #235), into `main`.** After it merges, `main`'s build pushes `ghcr.io/sight-hkust/haputele-caddy:sha-<commit>`.
   - Make the `haputele-caddy` package public in GHCR's package settings: the VM pulls without logging in. Check it from a machine with no registry login:
     ```sh
     DOCKER_CONFIG=$(mktemp -d) docker manifest inspect ghcr.io/sight-hkust/haputele-caddy:sha-<commit> > /dev/null && echo public
     ```
   - Pin it: set `docker_image_caddy = "ghcr.io/sight-hkust/haputele-caddy:sha-<commit>"` in `deployment/terraform.tfvars` (PR), then apply from `main`.
   - Check on the VM that Caddy has the module:
     ```sh
     dc images caddy
     dc exec caddy caddy list-modules | grep rate_limit
     ```
     Expect `haputele-caddy` and `http.handlers.rate_limit`.
3. **`main` merged into `feature/issue-218-ory-auth`,** so the integration branch has #243 and #245. After a rollback (section 3), do this only once the revert of the cutover merge has itself been reverted on `main` ("To try again"). Before that, this merge carries the revert onto the integration branch and removes the Ory work there too.
4. **#251, Caddy serves Kratos and Hydra behind the allowlist and rate limits (issue #239), into `feature/issue-218-ory-auth`.** It needs steps 2 and 3 first: its playbook checks the Caddyfile with `docker_image_caddy`, and stock Caddy refuses `rate_limit`.
5. **CI is green** on `feature/issue-218-ory-auth`.

**Only part of Phase 3 can be live before the cutover.** The Deployment workflow applies only from `main` (`deploy.yml`: `github.ref == 'refs/heads/main'`). So the Phase 3 work on the integration branch goes live with the cutover deploy itself: Kratos and Hydra (#237), the app's own database role (#238), Caddy's Ory routes and limits (#239), and the journal settings (#240). Steps 1.2 and 2.5 check them.

### 1.2 The plan shows no VM replacement

Run the plan from the integration branch, against production's state. Plans run from any branch; only `apply` needs `main`.

```sh
gh workflow run deploy.yml --ref feature/issue-218-ory-auth -f intent=plan
gh run list --workflow deploy.yml --limit 1
gh run watch <run-id>
gh run view <run-id> --log | grep -E 'Plan:|will be created|must be replaced|debian_vm'
```

Expect the nine new secrets (`deployment/random.tf`) as the only resources; the outputs `ansible_extra_vars` and `vault_ciphertext` change too:

```text
random_password.app_db, random_password.kratos_secrets_cookie,
random_password.kratos_secrets_cipher, random_password.kratos_secrets_default,
random_password.hydra_secrets_system, random_password.oidc_client_secret,
random_password.kratos_webhook_secret, random_password.kratos_db,
random_password.hydra_db
Plan: 9 to add, 0 to change, 0 to destroy.
```

`aws_lightsail_instance.debian_vm` must not appear. **Decide:** if it does, or anything else changes, stop. Replacing the VM destroys the database on its disk (plan §8.3, risk 1).

### 1.3 Production is healthy

On the VM:

```sh
dc ps
curl -fsS "https://<domain>/api/health?full=true"
```

Every service is `Up` (`db` also `healthy`), and the health check answers `"status":"ok"`. Fix anything that isn't before going on.

### 1.4 Production is empty, or the owner decides to reset it

Plan §7.1: the first-run wizard won't run on a system that was already set up, and old accounts that created clinical rows can't be deleted. Check on the VM:

```sh
dc exec -T db sh -c 'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT initialized_at FROM system_config;
SELECT 'accounts' AS rows_in, count(*) FROM accounts
UNION ALL SELECT 'doctor', count(*) FROM doctor
UNION ALL SELECT 'patients', count(*) FROM patients
UNION ALL SELECT 'appointments', count(*) FROM appointments
UNION ALL SELECT 'consultations', count(*) FROM consultations
UNION ALL SELECT 'queue_entries', count(*) FROM queue_entries
UNION ALL SELECT 'doctor_invites', count(*) FROM doctor_invites;
SQL
```

- **Empty:** `initialized_at` is blank and every count is 0. Go on.
- **Not empty. Decide:**
  - **The data is disposable:** reset the app database in the window (step 2.3). Every account, patient, appointment and consultation goes. Files in object storage stay, with nothing pointing at them.
  - **The data must be kept:** stop. The hard cutover was decided for an empty system and needs revisiting (plan §7.1). This runbook doesn't cover keeping data.

### 1.5 Backups are ready

A backup of the app database, `kratos` and `hydra` is required before the cutover (plan §7.4, §8.4). The backup tooling isn't built yet; step 2.2 gives a `pg_dump` fallback.

- Decide where the dumps go. Not only on the VM: losing the VM is what they guard against.
- Test that a dump restores, on a machine other than production (plan §8.4). Section 3's restore commands work there too.

### 1.6 Merge and build the release

The owner does this close to the window. After the merge, every deploy from `main` is the cutover, so `main` can no longer ship a fix to the old release (plan §7.2).

1. **Decide** whether Phase 4's tests (#253, #254) must be merged and green first.
2. Merge `feature/issue-218-ory-auth` into `main`. Note the merge commit's SHA for a rollback.
3. Tag the release on that commit, and wait for the "Build Docker images" workflow to go green for the tag:
   ```sh
   git tag v<release> <merge-sha>
   git push origin v<release>
   gh run list --workflow docker.yml --limit 3
   ```
4. Check the images exist:
   ```sh
   docker manifest inspect ghcr.io/sight-hkust/haputele-backend:<release> > /dev/null && echo backend ok
   docker manifest inspect ghcr.io/sight-hkust/haputele-frontend:<release> > /dev/null && echo frontend ok
   ```
5. Pin them in `deployment/terraform.tfvars` (`docker_image_backend`, `docker_image_frontend`) in a PR, and merge it. Merging deploys nothing.
6. Run the plan from `main`, as in step 1.2:
   ```sh
   gh workflow run deploy.yml --ref main -f intent=plan
   ```
   Expect the same nine secrets and no `debian_vm`.

### 1.7 People are ready

- **Decide** who the sys-admin is, and their sign-in email. Use a working mailbox: the sys-admin's setup codes are never emailed (D25), but a working mailbox lets them reset their own password. A placeholder address leaves only the emergency command (step 2.6).
- Agree the window. Admins should be free that day to recreate accounts.
- Send the first message a week before ([comms](ory-cutover-comms.md), message 1).

---

## 2. In the window

### 2.1 Start

Send the cutover-day message ([comms](ory-cutover-comms.md), message 2). Nobody uses the app until the window ends.

### 2.2 Back up

On the VM. Before the cutover deploy, `kratos` and `hydra` don't exist yet in production; list the databases to check:

```sh
dc exec -T db sh -c 'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -l'
```

Dump the app database, and `kratos` and `hydra` too if they're listed. The dumps hold patient data and password hashes, so `umask 077` keeps them readable by `admin` alone:

```sh
umask 077
B=~/backups/$(date -u +%Y%m%dT%H%MZ); mkdir -m 700 -p "$B"
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$B/app.dump"
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d kratos -Fc' > "$B/kratos.dump"   # only if listed
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d hydra -Fc' > "$B/hydra.dump"     # only if listed
dc exec -T db pg_restore -l < "$B/app.dump" | head -5
echo "$B"
```

The last check prints the dump's header (`dbname: haputele`). Then copy the folder off the VM, from your own machine, and keep it private there too:

```sh
umask 077
scp -r admin@<domain>:backups/<stamp> .
chmod -R go-rwx <stamp>
```

### 2.3 Reset the app database (only if decided in step 1.4)

This deletes all app data. Do it only after step 2.2.

```sh
dc stop api frontend
dc exec -T db sh -c 'dropdb -U "$POSTGRES_USER" --force "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
```

Leave `api` and `frontend` stopped: the deploy starts the new ones, and the new `api` migrates the empty database and prints a fresh setup token.

### 2.4 Deploy

Run the Deployment workflow from `main`, intent `apply`, with `image_tag` left blank so it uses the pins from step 1.6. In GitHub: Actions → Deployment → Run workflow. Or:

```sh
gh workflow run deploy.yml --ref main -f intent=apply
gh run list --workflow deploy.yml --limit 1
gh run watch <run-id>
```

On this first run, the playbook (`deployment/ansible/playbook.yml`):
1. renders Kratos's and Hydra's config into `/opt/haputele/ory/`, and `.env` and the Caddyfile, checking the Caddyfile with `docker_image_caddy` first;
2. creates the app's, Kratos's and Hydra's database roles and the `kratos` and `hydra` databases (`db-init`);
3. finds `kratos` and `hydra` fresh and migrates them;
4. brings the stack up (`api` runs the app's migrations as it starts);
5. registers the `haputele-web` OAuth2 client with Hydra (`hydra-client`).

If it fails:
- **Before "Bring the stack up":** no app container has been replaced ("Start the database" may have restarted `db`). Without step 2.3's reset, the old stack still serves. After it, `api` and `frontend` stay stopped on the empty database. Either way, fix the cause and run `apply` again.
- **At "Stop before an Ory upgrade's migrations":** a first migration stopped partway. Migrate by hand as in [`ory-upgrade.md`](ory-upgrade.md) step 5; `kratos` and `hydra` hold nothing yet, so no extra backup is needed.
- **At or after "Bring the stack up":** the new stack is running. Fix and run `apply` again, or roll back (section 3). **Decide:** owner.

### 2.5 Check the deploy

On the VM:

```sh
dc ps
```

`db`, `kratos` and `hydra` are `healthy`; `api`, `identity-reconcile`, `frontend`, `livekit` and `caddy` are `Up`. The one-shot jobs (`db-init`, `kratos-migrate`, `hydra-migrate`, `hydra-client`) don't appear.

From anywhere:

```sh
curl -fsS "https://<domain>/api/health"
curl -fsS "https://<domain>/api/health?full=true"
curl -fsS "https://<domain>/api/setup/status"
```

- `/api/health` answers `"status":"ok"` and `"version":"v<release>"`.
- `?full=true` answers `"status":"ok"`.
- `/api/setup/status` answers `"state":"unclaimed"`, `"kratosReady":true` and `"oidcClientReady":true`. If either is `false`, wait a minute and ask again; the setup wizard waits for both too.

Caddy serves only the allowlist under `/.ory/` (plan §8.5):

```sh
for p in /.ory/kratos/public/self-service/login/browser \
         /.ory/kratos/public/sessions/whoami \
         /.ory/kratos/public/self-service/registration/browser \
         /.ory/hydra/.well-known/openid-configuration; do
  printf '%s ' "$p"; curl -s -o /dev/null -w '%{http_code}\n' "https://<domain>$p"
done
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Sec-Fetch-Site: cross-site' \
  "https://<domain>/.ory/kratos/public/self-service/login"
```

Expect `303` for `login/browser` (Kratos redirects to `/login`), then `404` for the other three, and `404` for the cross-site POST. A 429 check isn't needed. Don't run `ory/spikes/subpath/probe.py` against production: it trips the limits on purpose, and the global recovery cap would block recovery for everyone for a minute.

### 2.6 Claim the system

**Operator:** get the setup token on the VM. It's printed in the `api` log and written to `/data/setup-token` in the container:

```sh
dc logs api | grep -A3 "setup token"
dc exec api cat /data/setup-token
```

Give it to the sys-admin in person, or over a channel the owner trusts: whoever holds it can name the sys-admin. It works until the sys-admin first signs in.

**Sys-admin:** on a trusted computer, open `https://<domain>/setup`.

1. **Setup token:** paste it, then "Verify token". The wizard waits until Kratos and the OIDC client are ready.
2. **Configure:** the sys-admin's sign-in email (from step 1.7), the institute's name, address, phone and email, the app and export timezones (default `Asia/Colombo`) and the master consent version (default `v1`). Then "Set up the system".
3. **Your password:** the setup code is shown once. "Choose your password" opens `/recovery` with the code filled in. Choose a password: at least 10 characters, not like the email, not a known leaked password.
4. **Sign in** at `https://<domain>/login` with the email and the new password. This first sign-in completes setup.

Check:

```sh
curl -fsS "https://<domain>/api/setup/status"
```

Expect `"state":"ready"`. The token is spent and its file deleted.

**If something goes wrong:**
- **Lost the code, or typed the wrong email, before the first sign-in:** open `/setup` again with the same token and choose "Get a new setup code", with a corrected email if needed.
- **The sys-admin is locked out after setup is complete:** on the VM, this gives them a new setup code and ends their sessions and old password (plan §3.8):
  ```sh
  dc exec api python -m app.scripts.sysadmin_setup_code
  dc exec api python -m app.scripts.sysadmin_setup_code --email <new-email>
  ```

The sys-admin's home, System (`/sysadmin`), now shows the getting-started checklist: add an admin, add a health worker. Each links to Accounts. It goes away once both are done.

### 2.7 Recreate accounts

Everyone needs a new account. The admins' steps, in plain words, are [comms](ory-cutover-comms.md) message 3.

- **Admins (sys-admin):** Accounts (`/sysadmin/accounts`) → "Add account", role Admin, their email. The setup code is shown once and never emailed (D25): hand it over in person.
- **Health workers:** admins use Health workers (`/admin/healthworkers`) → "Add health worker"; the sys-admin uses Accounts → "Add account". For someone with no mailbox, use a placeholder address such as `name@haputele.local` (`PLACEHOLDER_EMAIL_DOMAIN`): nothing is ever sent there. The code is shown once to hand over, or, for a real address, emailed if "Email the setup code to …" is ticked.
- **Doctors:** admins use Doctors (`/admin`) → "Create doctor" (`/admin/doctors/new`); the sys-admin uses Accounts → "Add account" → Doctor.
  - **Invite by email:** the doctor gets a link, fills in their profile and chooses a password. An admin then approves them; until then, sign-in says they're waiting for approval.
  - **Create manually:** if the admin already has all the doctor's details. The doctor is approved at once; their setup code is emailed or shown.
- **Codes last 24 hours and work once.** An unused account shows "Awaiting setup", then "Setup expired". "Reset password" on the account gives a new code; for a doctor, "Issue a new setup code" or "Email a new setup code".
- **One clinic shares the limits.** Per address and per minute, Caddy allows 30 sign-in attempts, 10 code submissions (setup or recovery) and 10 password saves, and 30 code submissions across everyone (`caddy_rate_limits` in `group_vars/all.yml`, plan §3.7). Staff behind one clinic connection share an address, so don't have everyone set a password in the same minute. Past a limit, the screen says "Too many attempts right now. Wait a minute, then try again. If it keeps happening, tell your administrator."

### 2.8 How to tell it worked

- `/api/setup/status` says `"state":"ready"`.
- One person of each role signs in with their email: the sys-admin, an admin, a health worker, and an approved doctor.
- Someone with a working mailbox resets their password from "Forgot your password? Reset it" on `/login`. The code arrives by email and works for 15 minutes.
- The audit trail has the claim, the codes and the sign-ins:
  ```sh
  dc exec -T db sh -c 'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT occurred_at, event, username, actor FROM auth_events ORDER BY occurred_at"'
  ```
  Expect `setup_claimed`, `setup_code_issued`, `setup_completed`, `signed_in`, and `setup_code_used` for each new account that chose a password.
- The reconcile loop runs without errors, and nothing was refused for rate:
  ```sh
  dc logs --since 30m identity-reconcile
  sudo journalctl CONTAINER_TAG=haputele-caddy-1 --since "1 hour ago" | grep -c '"status":429'
  ```

### 2.9 End the window

The owner signs off. Send the "it's done" part of message 2. Keep the pre-cutover dumps until the owner says otherwise.

---

## 3. Rollback (plan §7.4)

**Decide within the window (owner).** Roll back if the deploy can't be fixed, the claim fails, or people can't sign in. Everything created after the cutover is lost: accounts, patients, appointments.

Rollback restores the databases first, then puts `main` back on the previous release. Restore first: the previous image's entrypoint runs `alembic upgrade head`, and it won't start on a database at a revision it doesn't know. Don't use `alembic downgrade` instead: `0024_drop_account_password` dropped the old password hashes for good.

1. **Stop the new app and Ory** (VM):
   ```sh
   dc stop api identity-reconcile frontend kratos hydra
   ```
2. **Restore the app database** from the pre-cutover dump (step 2.2), copied back to the VM if needed:
   ```sh
   B=~/backups/<stamp>
   dc exec -T db sh -c 'dropdb -U "$POSTGRES_USER" --force "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
   dc exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error' < "$B/app.dump"
   ```
3. **Drop `kratos` and `hydra`.** They didn't exist before the cutover. Restoring only the app database would leave identities in Kratos, and the next attempt would fail with `email_taken`.
   ```sh
   dc exec -T db sh -c 'dropdb -U "$POSTGRES_USER" --force --if-exists kratos && dropdb -U "$POSTGRES_USER" --force --if-exists hydra'
   ```
4. **Put `main` back** (owner): revert the merge and the image pin from step 1.6 (items 2 and 5), in one PR, and merge it.
   ```sh
   git revert -m 1 <merge-sha>   # without -m 1 if it was a squash merge
   git revert <pin-commit-sha>
   ```
   Note the SHA of the commit on `main` that undoes the merge (the PR's squash commit, if it was squash-merged). Trying again needs it.
5. **Deploy** from `main`, as in step 2.4. The plan should destroy the nine `random_password` secrets and leave `aws_lightsail_instance.debian_vm` alone. The previous playbook removes the `kratos`, `hydra` and `identity-reconcile` containers (`up --remove-orphans`).
6. **Check:**
   ```sh
   dc ps
   curl -fsS "https://<domain>/api/health"
   ```
   `/api/health` shows `"version":"v<previous>"`, and there's no `kratos` or `hydra` in `dc ps`. Sign in with an old account.
7. **Tell people** the switch is postponed and their old sign-in still works.

Optional: `sudo rm -r /opt/haputele/ory` removes the rendered Kratos and Hydra configs, whose secrets are now unused. The `haputele_app`, `kratos` and `hydra` database roles stay; the next attempt's `db-init` reuses them.

**Why not only the `image_tag` input?** Plan §7.4 says to redeploy the previous image with it. After the merge, that runs the old image under the new playbook and compose file, which run Ory's jobs on the backend image: `hydra-client` runs `python -m app.scripts.ensure_oidc_client` and `identity-reconcile` runs `python -m app.scripts.identity_reconcile`. Images from before the merge (`<previous>`) have neither. The old app would start, but the deploy would end failed at "Register the app's OAuth2 client with Hydra", and `identity-reconcile` would restart in a loop. Use `image_tag=<previous>` only as a stopgap while the revert is merged, and only after steps 1–3.

**To try again** (owner):

1. **Revert the revert on `main` first,** in a PR, and merge it. `<revert-sha>` is the commit noted in step 4.
   ```sh
   git revert <revert-sha>
   ```
   Merging `feature/issue-218-ory-auth` into `main` again isn't enough: git counts its commits as merged already, so the Ory changes wouldn't come back.
2. **Only then merge `main` into `feature/issue-218-ory-auth`** if it needs anything from `main` (step 1.1, item 3). Before step 1, that merge carries the revert onto the integration branch and removes the Ory work there too.
3. **Start from step 1.2.** In step 1.6, merging the integration branch brings any fixes made since the rollback. Tag and pin a new `<release>`. The `kratos` and `hydra` databases are fresh, and Terraform makes new secrets.
