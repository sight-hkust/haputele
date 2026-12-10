# Runbook: upgrading Kratos and Hydra

How to watch for Ory releases and advisories, and how to upgrade production's Kratos and Hydra. The policy is in [`docs/ory-auth-migration.md`](../ory-auth-migration.md) §8.5: we run free OSS Ory (D1), so fixes arrive only with releases, twice a year from 2027. The first deploy of Ory is the cutover, [`ory-cutover.md`](ory-cutover.md).

Kratos and Hydra share one version number and are upgraded together. The pinned version is `v26.2.0`; production runs it from the cutover on.

## Who does what

- **Watcher:** a named person who checks for releases and advisories every week. The owner names them.
- **Owner:** decides whether and when to upgrade, merges, and decides on a rollback.
- **Operator:** runs the Deployment workflow and the commands on the VM. Their SSH key must be in `operator_authorized_keys` (`deployment/ansible/group_vars/all.yml`).

## Placeholders

- `<domain>`: the site's hostname, Terraform's `domain` (`deployment/variables.tf`, default `haputele.sightprojects.app`). Check it's the live one; this runbook can't.
- `<new>`: the Ory release, for example `v26.3.0` (Ory's tags start with `v`).
- `<stamp>`: a folder name for a backup, made by the commands below. It's the backup's time in UTC, for example `20270315T0200Z`.
- `<backup-time>`: the same time for SQL, for example `2027-03-15 02:00+00`.

## Commands on the VM

Sign in as `admin` and work in `/opt/haputele`. The `dc` function is the `docker compose` command the playbook runs.

```sh
ssh admin@<domain>
cd /opt/haputele
dc() { sudo docker compose --env-file .env -f docker-compose.prod.yml "$@"; }
```

---

## 1. Watch for releases and advisories

**Every week (watcher):**

```sh
gh api repos/ory/kratos/releases/latest --jq '.tag_name + " " + .published_at'
gh api repos/ory/hydra/releases/latest --jq '.tag_name + " " + .published_at'
gh api repos/ory/kratos/security-advisories --jq '.[] | [.published_at, .ghsa_id, .severity, .summary] | @tsv'
gh api repos/ory/hydra/security-advisories --jq '.[] | [.published_at, .ghsa_id, .severity, .summary] | @tsv'
grep -n 'oryd/' deployment/ansible/files/docker-compose.prod.yml
```

The last line is what production runs. Also:
- On GitHub, watch `ory/kratos` and `ory/hydra` with Watch → Custom → Releases, so a release reaches your inbox.
- Dependabot's `ory` group (`.github/dependabot.yml`) checks every Monday and opens a PR when a new `oryd/*` image is out. Its entry is for the repo root (`directory: /`), so expect it to bump `docker-compose.yml`, which is dev; step 2 makes sure production's file moves with it.

**Decide (owner):**
- **An advisory for an endpoint on Caddy's allowlist** (`@kratos` and `@hydra` in `deployment/ansible/templates/Caddyfile.j2`): upgrade now. If there's no OSS fix, revisit D1: buy the Continuous Security License or move to Ory Network (plan §8.5, §8.6).
- **An advisory for anything else:** the allowlist answers 404 for it, so upgrade at the next planned window.
- **A release with no advisory:** upgrade within a few weeks, so the next urgent upgrade is a small step.

## 2. Prepare the bump

One PR into `main`. Before the cutover, production doesn't run Ory yet: target `feature/issue-218-ory-auth` instead, and skip item 7 and steps 3–7.

1. **Read the release notes** for both, and Ory's upgrade guide (<https://www.ory.com/docs/oss/upgrading>). Look for config keys that changed, SQL migrations, and changes to the paths on the allowlist.
2. **Bump the eight pins**, four in each compose file. `backend/tests/test_ory_prod_config.py` (`test_ory_images_match_dev`) fails if they differ.
   ```sh
   grep -n 'oryd/' docker-compose.yml deployment/ansible/files/docker-compose.prod.yml
   ```
   Change `oryd/kratos:v26.2.0` and `oryd/hydra:v26.2.0` to `<new>` on every line it lists (`kratos-migrate`, `kratos`, `hydra-migrate`, `hydra`). On a Dependabot PR, check which of the two files it changed, and add the other to the same PR.
3. **Config changes:** make them in both the dev config (`ory/kratos/kratos.yml`, `ory/hydra/hydra.yml`) and production's templates (`deployment/ansible/templates/kratos.yml.j2`, `hydra.yml.j2`). `test_ory_prod_config.py` holds them in step. Put in only what `<new>` needs; leave other config changes for a later PR, after the upgrade. The old Kratos and Hydra may run the new config before they're replaced (step 4).
4. **Migration commands:** on `v26.2.0`, `migrate sql` prints a deprecation warning (Hydra suggests `migrate sql up`). If `<new>` drops the old form, change the `command` of `kratos-migrate` and `hydra-migrate` in both compose files, and the playbook's "Read the Ory migration status" task.
5. **Behaviour the code relies on:** comments and tests name what was verified on `v26.2.0`. Re-check each:
   ```sh
   grep -rn 'v26\.2\.0' backend frontend/src docs
   ```
6. **Test on the dev stack** (the last line needs `backend/requirements-dev.txt` installed):
   ```sh
   docker compose --profile ory up -d --wait kratos hydra
   python3 ory/smoke.py
   (cd backend && pytest tests/test_ory_prod_config.py -v)
   ```
   If Phase 4's contract job (#253) and Playwright tests (#254) are merged, they must pass on the PR too.
7. **Rehearse the migration on a copy of production's data** (plan §8.5: there's no staging environment). Take a backup (step 3), copy `kratos.dump` and `hydra.dump` to a machine the owner approves, and run the new migrations on them with the dev stack, from the PR's branch:
   ```sh
   docker compose up -d --wait db
   docker compose exec -T db createdb -U hapu kratos_rehearsal
   docker compose exec -T db pg_restore -U hapu -d kratos_rehearsal --no-owner --exit-on-error < kratos.dump
   docker compose run --rm --no-deps -e DSN='postgres://hapu:hapu@db:5432/kratos_rehearsal?sslmode=disable' kratos-migrate
   docker compose run --rm --no-deps -e DSN='postgres://hapu:hapu@db:5432/kratos_rehearsal?sslmode=disable' kratos-migrate migrate sql status --read-from-env
   ```
   Do the same for `hydra.dump` with `hydra_rehearsal` and `hydra-migrate`. Every line of the status should end in `Applied`. `hapu`/`hapu` are the dev defaults; use yours if your `.env` sets others. The dumps hold staff emails and password hashes: delete every copy afterwards.

CI runs `test_ory_prod_config.py` only when the PR touches `backend/**`, or, once #248 is merged, `ory/**` or `deployment/**`. A PR that bumps production's compose file does, after #248. Otherwise run it locally as in item 6.

## 3. Back up

Required before every Ory upgrade (plan §8.4, §8.5). The backup tooling isn't built yet; this is the `pg_dump` fallback. Dump all three. A rollback restores `kratos` and `hydra` (step 7); the app's dump is the fallback if its database is damaged too.

On the VM. The dumps hold patient data and password hashes, so `umask 077` keeps them readable by `admin` alone:

```sh
umask 077
B=~/backups/$(date -u +%Y%m%dT%H%MZ); mkdir -m 700 -p "$B"
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$B/app.dump"
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d kratos -Fc' > "$B/kratos.dump"
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d hydra -Fc' > "$B/hydra.dump"
ls -l "$B"
```

Also keep the Kratos and Hydra config the playbook rendered, to put back if step 4 stops (it holds secrets; `cp -a` keeps its owners and modes):

```sh
sudo cp -a /opt/haputele/ory "$B.ory"
```

Copy the dumps off the VM, from your own machine, and keep them private there too:

```sh
umask 077
scp -r admin@<domain>:backups/<stamp> .
chmod -R go-rwx <stamp>
```

A dump is only usable with the secrets it was made under: Kratos's `secrets.cipher` and Hydra's `secrets.system` (plan §8.4). They live in Terraform's state (`random.tf`) and must not be rotated in the same change.

## 4. Deploy

Pick a quiet hour. Sessions people already have keep working; new sign-ins wait while Kratos and Hydra restart (plan §6, risk 6).

1. Merge the PR into `main` (owner).
2. Run the Deployment workflow from `main`, intent `apply`:
   ```sh
   gh workflow run deploy.yml --ref main -f intent=apply
   gh run list --workflow deploy.yml --limit 1
   gh run watch <run-id>
   ```
3. **Expect it to fail** at "Stop before an Ory upgrade's migrations", with:
   ```text
   kratos has N pending migrations on a database with M applied: an Ory upgrade, or a first
   migration that stopped partway. Back up the kratos and hydra databases, then rerun the
   playbook with -e ory_migrate_upgrade=true.
   ```
   By then the playbook (`deployment/ansible/playbook.yml`) has, in this order:
   1. rendered `kratos.yml` and `hydra.yml`, and copied `identity.schema.json` and `courier.jsonnet`, into `/opt/haputele/ory/`;
   2. rendered `.env` and the Caddyfile, and copied the compose file;
   3. pulled the new images;
   4. started `db` and run `db-init`.

   Nothing has migrated, and no Kratos or Hydra container has been replaced: the old versions still run. **But they read their config from `/opt/haputele/ory/`, and Kratos reloads it when the file changes** (PR #259's SSO spike saw this on the dev stack); assume Hydra may too. So if the bump changed the config, the old versions may already run the new config. Go on to step 5 now. To stop here instead, put back the config from step 3:
   ```sh
   sudo cp -a ~/backups/<stamp>.ory/. /opt/haputele/ory/
   dc ps
   ```
   If `kratos` or `hydra` isn't `healthy`, `dc restart kratos hydra` restarts the old containers. Don't run `dc up` here: it would start the new versions on the unmigrated databases.

   If a release has no migrations, the playbook doesn't stop: skip step 5.

   If it fails at "Check the migration status was read", `<new>` changed the output of `migrate sql status`. Fix the playbook in a PR; don't migrate by hand.

## 5. Migrate

**Gap: the workflow can't pass `ory_migrate_upgrade` (#268).** The playbook migrates past the stop only when run with `-e ory_migrate_upgrade=true` (`playbook.yml`, `group_vars/all.yml`). The Deployment workflow's Ansible step has fixed arguments and no input for it, and running the playbook elsewhere needs the Terraform state and the vault password that the workflow sets up. Until the workflow has an input for it, run the playbook's remaining steps on the VM by hand. They're the same commands the playbook runs.

On the VM, after step 3's backup:

```sh
dc run --rm kratos-migrate
dc run --rm hydra-migrate
dc run --rm kratos-migrate migrate sql status --read-from-env | awk '{print $NF}' | sort | uniq -c
dc run --rm hydra-migrate migrate sql status --read-from-env | awk '{print $NF}' | sort | uniq -c
```

Every migration should now be `Applied`, none `Pending`. Then start the new Kratos and Hydra, and register the OAuth2 client, as the playbook's last two tasks do:

```sh
dc up -d --remove-orphans
dc run --rm hydra-client
```

Then run the Deployment workflow's `apply` again, as in step 4. With nothing pending it no longer stops, and it should end green.

## 6. Check

On the VM:

```sh
dc ps
dc exec kratos kratos version
dc exec hydra hydra version
dc logs --since 15m kratos hydra identity-reconcile
```

`kratos` and `hydra` are `healthy` and report `<new>`. The logs show no errors.

From anywhere:

```sh
curl -fsS "https://<domain>/api/health?full=true"
curl -fsS "https://<domain>/api/setup/status"
for p in /.ory/kratos/public/self-service/login/browser \
         /.ory/kratos/public/sessions/whoami \
         /.ory/kratos/public/self-service/registration/browser \
         /.ory/hydra/.well-known/openid-configuration; do
  printf '%s ' "$p"; curl -s -o /dev/null -w '%{http_code}\n' "https://<domain>$p"
done
```

Health says `"status":"ok"`, setup says `"state":"ready"`, and the allowlist answers `303` for `login/browser` and `404` for the rest.

Then sign in once with a real account. If someone has a working mailbox, have them reset their password from "Forgot your password? Reset it": that checks Kratos's mail still reaches the app.

## 7. Rollback

**Decide (owner).** Roll back if sign-in or recovery is broken and can't be fixed quickly. Restore `kratos` and `hydra` from step 3's backup, and leave the app database as it is. The upgrade doesn't change the app database, and restoring it would lose every patient, appointment and consultation since the backup. Step 6 instead fixes the accounts that changed since. This assumes the bump added no app migration (`backend/alembic/versions/`). If it did, restore `app.dump` too, as in the cutover runbook's section 3, step 2, and all app data since the backup is lost.

1. **Stop the app and Ory:**
   ```sh
   dc stop api identity-reconcile frontend kratos hydra
   ```
2. **Restore `kratos` and `hydra`.** `db-init` recreates them, empty and owned by their roles, before the restore:
   ```sh
   B=~/backups/<stamp>
   dc exec -T db sh -c 'dropdb -U "$POSTGRES_USER" --force kratos && dropdb -U "$POSTGRES_USER" --force hydra'
   dc run --rm db-init
   dc exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d kratos --exit-on-error' < "$B/kratos.dump"
   dc exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d hydra --exit-on-error' < "$B/hydra.dump"
   ```
3. **Revert the bump** on `main` (owner), and merge it:
   ```sh
   git revert <bump-commit-sha>
   ```
4. **Deploy** from `main`, intent `apply`, as in step 4. The restored databases are at the old version, so nothing is pending and the playbook doesn't stop.
5. **Check** as in step 6, expecting the old version.
6. **Fix the accounts that changed after the backup.** Kratos is back at the backup; the app isn't.
   - An account created or reset after the backup links an identity Kratos no longer has, so it can't sign in. The reconcile loop lists these but doesn't fix them:
     ```sh
     dc logs --since 15m identity-reconcile | grep "which Kratos doesn't have"
     ```
   - A password chosen or changed after the backup is back to the old one, or to none:
     ```sh
     dc exec -T db sh -c 'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
     SELECT DISTINCT username FROM auth_events
     WHERE occurred_at >= '<backup-time>'
       AND event IN ('password_changed', 'recovered', 'setup_code_used', 'password_reset');
     SQL
     ```
   For each account on either list, the sys-admin or an admin uses "Reset password" on it, and the person chooses a password again with the new setup code. For the sys-admin's own account, use `dc exec api python -m app.scripts.sysadmin_setup_code` ([cutover runbook](ory-cutover.md) step 2.6). Identities that no account links any more (accounts deleted or reset after the backup) are deleted by the reconcile loop's next run. If there are more than 25 (`IDENTITY_RECONCILE_MAX_ORPHAN_DELETES`), it deletes none and logs "refusing to delete".

Clinical data is kept. What's lost is Kratos's and Hydra's changes since the backup: passwords, setup codes and their sessions. Tell the admins which accounts they need to reset.
