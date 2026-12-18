# HapuTele

Telemedicine platform for the HapuTele program — a FastAPI + Postgres backend in `backend/`, a Next.js 14 (App Router) frontend in `frontend/`, and an S3-compatible object store for blobs (signatures, rubber stamps, attachments), all orchestrated by `docker compose`. In dev the object store is a local `rustfs` container; in prod it points at real S3. Video transport is LiveKit (Cloud or self-hosted).

The live API contract is browsable at `/docs` (Swagger) once the stack is up; the database schema is defined by the Alembic migrations under `backend/alembic/versions/`.

## Run with Docker

```bash
cp .env.example .env             # first time only — adjust JWT_SECRET, passwords, LiveKit + S3 creds
docker compose up --build        # builds and starts db + rustfs + api + frontend
```

Once the containers are up:

| Service  | URL                                  |
|----------|--------------------------------------|
| Frontend | http://localhost:3000                |
| API      | http://localhost:8000                |
| Swagger  | http://localhost:8000/docs           |
| Health   | http://localhost:8000/health         |
| Setup status | http://localhost:8000/setup/status |
| Object store (rustfs console) | http://localhost:9001 (login with `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY`) |

`GET /health` is a pure liveness probe (no DB/S3 dependency) returning `{"status": "ok", "uptime": <seconds>, "version": <git ref>, "build_date": <UTC ISO-8601 build timestamp>, "hostname": <container hostname>, "commit": <git sha>}`. `version` / `build_date` / `commit` are baked into the image at build time (CI passes the git ref, sha, and build timestamp; local builds fall back to `dev` / `unknown` markers).

`?full=true` switches `/health` to a readiness probe: Postgres (`SELECT 1`), the object store (`head_bucket`), and LiveKit (TCP reachability of `LIVEKIT_URL`; empty URL → `not_configured`, which is not a failure) are checked concurrently. Every check is hard-bounded at ~2s and the whole probe is capped at 3s — a hung check is abandoned and reported as `timed out`, so the response can never stall. The response gains a `dependencies` block where each probed entry carries its measured `latency_ms`; error entries carry the exception class name only (internal endpoints stay out of the unauthenticated body; full detail goes to the api logs). Any failing configured dependency → `status: "degraded"` + `503`. Results are single-flight and cached for ~2s, so hammering the probe does not multiply connections to the backing services.

### Ory (Kratos and Hydra), opt-in

Kratos and Hydra are being introduced to replace the in-house login. The app doesn't use them yet, so they only start with the `ory` profile:

```bash
docker compose --profile ory up -d    # or set COMPOSE_PROFILES=ory in .env
python3 ory/smoke.py                  # checks the stack end to end (standard library only)
```

| Service  | URL |
|----------|-----|
| Kratos (identity) | http://localhost:4433 public, http://localhost:4434 admin |
| Hydra (OIDC provider) | http://localhost:4444 public, http://localhost:4445 admin |
| Mailpit (dev inbox for Kratos mail) | http://localhost:8025 |

They run with dev-only config and secrets from `ory/`, keep their data in the `kratos` and `hydra` databases of the same Postgres, and bind every port to loopback. 4433 and 4444 are fixed, because `ory/*.yml` names them; move the others with `KRATOS_ADMIN_PORT`, `HYDRA_ADMIN_PORT` and `MAILPIT_PORT`. The `kratos` and `hydra` databases are created on first start, also on an existing `db` volume. The migration plan is in [`docs/ory-auth-migration.md`](docs/ory-auth-migration.md).

Institutional SSO (plan §9) is off unless you add `docker-compose.sso.yml`, which turns Kratos's OIDC method on and runs a mock institution IdP, the `dev-clinic` provider, on http://localhost:8090:

```bash
docker compose -f docker-compose.yml -f docker-compose.sso.yml --profile ory up -d
# or, in .env: COMPOSE_FILE=docker-compose.yml:docker-compose.sso.yml
```

Its sign-in page takes any username as the subject. Signing in with it works only for an account that has linked it (Account security offers "Link <institution>" to an account at an institution whose providers include `dev-clinic`); an unlinked login creates nothing (message 4000001). To turn it off again, `up -d --remove-orphans` without the file. Production's providers are in group_vars: [`docs/runbooks/ory-sso-onboarding.md`](docs/runbooks/ory-sso-onboarding.md).

### Test video calls locally with Docker LiveKit

From the repo root, run `./scripts/local-livekit` to build and start the development stack with LiveKit. Open the app at `http://localhost:3000` (or your configured `FRONTEND_PORT`). The launcher uses Docker Compose 2.24.4+ and Python 3. It reads the current IPv4 address of `en0` on macOS. On Linux or a Mac using another interface, supply its address explicitly, for example `HAPUTELE_MEDIA_IP=192.168.1.25 ./scripts/local-livekit`. Run the launcher again after changing networks so Compose updates the published media ports and advertised address.

The browser reaches signaling through `ws://livekit.localhost:7880` on loopback. The same hostname resolves to the LiveKit service inside Compose. Media uses the host’s LAN address on UDP 7882 or TCP 7881. Keep `rtc.enable_loopback_candidate: false`. In the two-browser Docker Desktop test, signaling succeeded with loopback candidates while media checks received zero replies. Advertising the LAN address, publishing media there, and excluding the container loopback candidate produced two-way audio and video on both the release and main builds.

1. Use two browser profiles on the same computer. Sign in as a nurse and a doctor, and use a fresh test appointment with consent and vitals recorded.
2. Start the meeting as the nurse. Open the consultation and join as the doctor. Verify each side receives the other’s sound and moving video. Use headphones. In Chrome, `chrome://webrtc-internals` shows the selected candidate pair and incoming audio packets and decoded video frames.
3. If joining fails, run `./scripts/local-livekit logs --tail 100 livekit` and check the advertised IP against the current LAN address. The LiveKit check at `/health?full=true` verifies TCP reachability to signaling. Media requires a call. After an aborted join, the local webhook can move the appointment to `awaiting_notes` when the empty room closes, hiding Rejoin. Use a fresh appointment for the retry.

Use `./scripts/local-livekit down` to stop the stack and keep its volumes. The local override supplies development signing keys and configures room webhooks automatically. Production uses its own deployment configuration.

### First-run setup

First-run setup names the sys-admin; it never signs anyone in (plan §3.8). It has three states:

```text
unclaimed ──POST /setup/claim──▶ claimed ──sys-admin's first sign-in──▶ ready
```

- **unclaimed:** only `/setup/*` (and `/health`, `/docs`, `/redoc`, `/openapi.json`, the webhooks) answer; everything else returns `409 setup_required`. On a fresh `docker compose up` (empty volumes), the api container prints a banner to stdout with a setup token, and also writes it to `/data/setup-token` inside the container:

  ```bash
  docker compose logs api | grep -A3 "setup token"
  # or
  docker compose exec api cat /data/setup-token
  ```

  Open `/setup` and paste it. The wizard waits until Kratos and the OIDC client are ready, then `POST /setup/claim` takes the token, the institute identity, the timezones, the master consent version and the sys-admin's email (no password). It creates the sys-admin's account and a setup code, shown once.
- **claimed:** `/auth/*` opens too. The sys-admin enters the code on `/recovery`, chooses a password in Kratos, and signs in. The token still works until then: `POST /setup/reissue` gives a new code, optionally for a corrected email.
- **ready:** the sys-admin's first sign-in completes setup. The token is spent and its file deleted; `/setup/*` (except `/setup/status`) returns `409 setup_already_completed`. The sys-admin's home has a getting-started checklist for the team's accounts.

The request/response shapes are in Swagger at `/docs`.

**Emergency access.** If the sys-admin is locked out, a shell on the server can give them a new setup code (it ends their sessions and their old password):

```bash
docker compose exec api python -m app.scripts.sysadmin_setup_code [--email new@clinic.example]
```

### Default credentials

There are no pre-seeded accounts by default — account creation is owned entirely by the first-run wizard and the sys-admin UI (the old `seed.py` was removed in favour of this flow). Every account has a login email, and its username is derived from it. Nobody types a password into the app: each new account gets a setup code, and its person chooses a password in Kratos (D28).

| Role         | Created by |
|--------------|-----|
| sys-admin    | `POST /setup/claim`, in the first-run wizard |
| admin        | `POST /accounts` (sys-admin only) |
| healthworker | `POST /accounts` (sys-admin or admin) |
| doctor       | an email invite, or `POST /doctors`, from the admin or sys-admin UI |

All four roles sign in on the same `/login` page, with their email, through Kratos and Hydra; the account's role decides where they land.

**Who may create and manage whom.** `/accounts` serves both administrative roles, but the target roles each may touch are derived from the caller, not from a fixed list:

| Caller    | May create & manage      | Doctors                            |
|-----------|--------------------------|------------------------------------|
| sys-admin | admin, healthworker      | full lifecycle via `/doctors`      |
| admin     | healthworker             | full lifecycle via `/doctors`      |

An admin gets no reach over `admin` or `sys-admin` rows — not create, not reset-password, not even roster visibility, since `GET /accounts` withholds those rows rather than flagging them. That boundary is the point: an admin able to mint admins or reset an admin's password would have promoted itself to sys-admin. Every endpoint derives its gate from `manageable_roles()` in `routers/accounts.py`, and `tests/test_account_role_matrix.py` checks the whole caller × target × endpoint grid.

`sys-admin` is platform-administrative (logs, backups, observability) and is the **only** DB-enforced singleton (`accounts_one_sysadmin_idx`); it can only be minted by `/setup/claim`, never by `/accounts`. As of migration `0007_relax_role_singletons`, **admin and healthworker are no longer singletons** — the operator can create as many of each as needed via `POST /accounts`. (The old `accounts_one_admin_idx` / `accounts_one_healthworker_idx` indexes were a relic of the shared-kiosk `seed.py` era and have been dropped.)

### Common operations

```bash
docker compose logs -f api                          # tail backend logs
docker compose logs -f frontend                     # tail Next.js logs
docker compose exec api python -m app.scripts.bootstrap_setup_token  # re-print the setup token banner until setup completes
docker compose exec api cat /data/setup-token       # read on-disk setup token plaintext
docker compose exec db psql -U hapu haputele        # psql shell
docker compose down                                 # stop containers (keep all volumes)
docker compose down -v                              # stop AND wipe all volumes (db_data + api_data + rustfs_data)
```

### Schema migrations

Schema is owned by Alembic under `backend/alembic/versions/`. `entrypoint.sh` runs `alembic upgrade head` on every container start, so deploying a new migration is just a redeploy. `models.py` is a SQLAlchemy read/write helper — `Base.metadata.create_all` is never called, and CHECK constraints / partial unique indexes / triggers live only in migrations.

```bash
docker compose exec api alembic current             # show current revision
docker compose exec api alembic history             # list migrations
docker compose exec api alembic upgrade head        # apply pending
docker compose exec api alembic revision -m "..."   # author new migration
```

Adding a column requires both an Alembic migration AND a `models.py` mapping update. Adding a constraint requires a migration only. The migrations themselves are the table-by-table source of truth.

#### Migration 0017 — pre-existing whitespace usernames

`0017_username_no_whitespace` adds a CHECK forbidding whitespace in `accounts.username`. It applies the constraint `NOT VALID` first — which still rejects every new and updated row — and only promotes it with `VALIDATE CONSTRAINT` once it has confirmed the table is clean. On a clean database that all happens in one transaction and the end state is an ordinary validated constraint; **no operator action is needed.**

If the database already holds a whitespace-bearing username (possible before this policy shipped), the upgrade **succeeds anyway** and logs a `MANUAL REMEDIATION REQUIRED` banner listing the offending usernames in `repr()` form so the invisible character is visible. It does not repair them: `username` is the primary key, so trimming `' alice'` to `'alice'` can collide with an existing account or silently merge two people's records.

```bash
docker compose logs api | grep -A 30 "MANUAL REMEDIATION"   # see the offenders
docker compose exec db psql -U hapu haputele -c \
  "SELECT convalidated FROM pg_constraint WHERE conname = 'accounts_username_no_whitespace';"
```

Those accounts are already unreachable — login is an exact primary-key lookup against what the user types, and nobody can type a leading space they cannot see. For each one, either `DELETE FROM accounts WHERE username = '<old>';` or rename it to a name you have checked is free, then finish with `ALTER TABLE accounts VALIDATE CONSTRAINT accounts_username_no_whitespace;`.

## Configuration

Config can come from environment variables, a `.env` file, or an optional YAML file (`config.yaml`, path overridable with `CONFIG_FILE`). Precedence, highest → lowest, is **real env vars > `.env` > `config.yaml` > code defaults** (see `backend/app/config.py`). `.env.example` documents the env layer; `config.yaml.example` documents the same keys for the YAML layer. A missing YAML file is fine — it just contributes nothing.

Notable env vars (full schema and inline comments in `.env.example`):

| Var | Purpose |
|---|---|
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | Database init + composed into `DATABASE_URL` by `docker-compose.yml`. |
| `JWT_SECRET` / `JWT_ALG` / `JWT_EXPIRE_MIN` | Token signing (HS256, 8 h default). Also signs the short-lived sign-in-in-progress token. The JWT is delivered to the browser as an HttpOnly `session` cookie, not in the response body. |
| `COOKIE_SECURE` / `COOKIE_SAMESITE` / `COOKIE_DOMAIN` | Session cookie attributes. `COOKIE_SECURE=true` is the safe default — browsers refuse to send `Secure` cookies over plain HTTP, so production deploys work out of the box; set to `false` only for local HTTP dev. `COOKIE_SAMESITE=lax` blocks cross-site CSRF vectors. `COOKIE_DOMAIN` empty means host-only cookies (recommended). |
| `CORS_ALLOW_ORIGINS` | Comma-separated list of origins permitted to make credentialed requests. Empty (default) is correct when the frontend uses the built-in `/api` rewrite. Populate with explicit origins for cross-origin deploys — wildcard is forbidden in credentialed mode. |
| `MASTER_CONSENT_VERSION` | First-run prefill default for the setup wizard. Runtime value lives in `system_config.master_consent_version` after init; this env var is **not** consulted at request time post-init. |
| `APP_TIMEZONE` | First-run prefill default for the setup wizard, plus Postgres `TZ` and container clocks. Runtime display zone lives in `system_config.app_timezone` after init. |
| `LIVEKIT_URL` / `LIVEKIT_API_KEY` / `LIVEKIT_API_SECRET` | Video transport. If any is empty, `POST /appointments/{id}/meeting-token` fails closed with `422 livekit_not_configured`. The same `LIVEKIT_API_SECRET` verifies the signed webhook callbacks at `POST /livekit/webhook`. |
| `S3_ENDPOINT_URL` / `S3_REGION` / `S3_BUCKET` | Object storage target. In dev `S3_ENDPOINT_URL` points at the in-compose `rustfs` service (`http://rustfs:9000`); leave it **empty** for real AWS S3 so boto3 hits the regional endpoint. |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | Object-store credentials. Dev defaults are `rustfsadmin`/`rustfsadmin` (the rustfs container's keys); set real values in prod. |
| `S3_FORCE_PATH_STYLE` | Must be `true` for rustfs / minio / most non-AWS endpoints; set `false` for AWS S3. |
| `NEXT_PUBLIC_API_URL` | Browser-facing API URL (inlined into the client bundle at build time). When empty, the frontend uses its `/api/*` rewrite to reach the API over the compose bridge. |
| `NEXT_PUBLIC_KRATOS_PUBLIC_URL` | Browser-facing Ory Kratos public API for the recovery, setup-code and account-security screens (inlined at build time). Dev: `http://localhost:4433` (the `ory` profile). When empty, the frontend uses the same-origin `/.ory/kratos/public` path that Caddy proxies in production. |
| `POSTGRES_PORT` / `API_PORT` / `FRONTEND_PORT` / `S3_PORT` / `S3_CONSOLE_PORT` | Host-side port mappings only — never read inside containers. |

### Runtime configuration after init

Env/YAML config covers secrets and pre-boot infrastructure (DB URL, JWT secret, LiveKit keys, S3 endpoint/credentials, host ports). Everything else — institute identity, app timezone, export timezone, master consent version — is operator-set during first-run setup (`/setup/claim`) and persisted in the `system_config` table. Consumers read from the cached `LiveConfig` (`backend/app/services/system_config.py`); the env vars `MASTER_CONSENT_VERSION` / `APP_TIMEZONE` only exist now to prefill the setup wizard's form.

## Hosting

The compose stack is portable — copy this directory to any Docker host and run `docker compose up --build`. Leave the `ory` profile off: its config and secrets in `ory/` are for development only. For production override at minimum:

- `JWT_SECRET` (long random string)
- `POSTGRES_PASSWORD`
- **Serve over HTTPS** and keep `COOKIE_SECURE=true` (the default). The `Secure` flag means browsers won't send the session cookie over plain HTTP, which is the right behaviour for prod but will silently break any HTTP deployment.
- `CORS_ALLOW_ORIGINS=` only needs values if the browser talks to the API on a different origin than the frontend (e.g. `api.clinic.example.com` vs `clinic.example.com`). For the default `/api` rewrite, leave it empty.
- `LIVEKIT_API_KEY` / `LIVEKIT_API_SECRET` and a real `LIVEKIT_URL` (LiveKit Cloud or self-hosted). Point your LiveKit project's webhook at `POST /livekit/webhook` so meetings auto-finalise when a room closes.
- Object storage: set `S3_ENDPOINT_URL` to your S3 endpoint (or empty for AWS S3), a real `S3_BUCKET`, and real `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY`. The bundled `rustfs` container is **dev-only** — don't expose it as your production store.

No admin/healthworker accounts are auto-created — the sys-admin is created through `/setup/claim`, and admin/healthworker accounts are created afterwards from the sys-admin's getting-started checklist or `POST /accounts`.

After deploy, run through the first-run wizard from a trusted machine. The setup token is printed to the api container's stdout and written to `/data/setup-token` (in the `api_data` named volume); it works until the sys-admin's first sign-in, then becomes invalid.

### Automated AWS deployment (Terraform + Ansible)

`deployment/` provisions a single AWS Lightsail VM and runs the whole stack with `docker compose` behind Caddy (automatic TLS). It is driven by the **Deployment** GitHub Actions workflow (`.github/workflows/deploy.yml`, `workflow_dispatch` → intent `plan` / `apply` / `destroy`). There is no orchestrator — Nomad was removed.

How the pieces fit:

- **Terraform** (`deployment/*.tf`) only creates infrastructure and *generates secrets*. It makes the VM, firewall, and SSH key, and combines the sops-encrypted secrets (`secrets.yaml`: Cloudflare R2 + Resend) with auto-generated ones (`JWT_SECRET`, the Postgres password, LiveKit key/secret) into one file. That file is **ansible-vault-encrypted** by `deployment/scripts/ansible-vault-encrypt.sh` (deterministically, so it doesn't churn) and handed to the Ansible step as the `vault_ciphertext` output. The VM's launch script (`user_data`) only authorizes the deploy SSH key.
- **Ansible** (`deployment/ansible/`) runs as the next CI step over SSH: installs Docker, decrypts the vault, renders `/opt/haputele/.env` + a `Caddyfile`, and brings up `docker-compose.prod.yml` (Postgres, api, frontend, self-hosted LiveKit, Caddy). Non-secret config (domain, image tags, timezones, …) comes from Terraform outputs passed as `-e @vars.json`.

Operational notes:

- **Required CI secret:** `ANSIBLE_VAULT_PASSWORD` — used by Terraform to encrypt the vault and by Ansible to decrypt it.
- **Adding or rotating a secret re-runs Ansible; it doesn't rebuild the VM.** Secrets never go through `user_data`, which is ForceNew, and the instance ignores later `user_data` changes (`lifecycle.ignore_changes`, #234), so a secret can't take the VM, and the database on its disk, with it. (Changing the bundle, blueprint or zone still replaces it.) A new launch script reaches only VMs created after it. One exception: the postgres image reads `POSTGRES_PASSWORD` only when it creates the data directory, so a new Postgres password also needs `ALTER ROLE … PASSWORD` in the running database, or `api` can't connect.
- **Migrating off Nomad (one-time):** the old state still references the removed `nomad` provider, so run a `terraform destroy` of the previous stack before the first `apply`, or `terraform state rm` the `nomad_job.*` / `null_resource.wait_for_nomad` resources first.

Other production gaps to plug before any non-dev deployment:

- The bundled dev `docker-compose.yml` has no reverse proxy / TLS — put Caddy / Traefik / nginx in front of ports 3000 and 8000 if you deploy it directly. **TLS is mandatory** — `COOKIE_SECURE=true` is the default and browsers won't send the session cookie over plain HTTP. (The automated AWS deployment above already fronts the stack with Caddy + ACME TLS.)
- CORS defaults closed (`CORS_ALLOW_ORIGINS` empty) and uses `allow_credentials=True`. This is correct for the bundled `/api` rewrite where every browser request is same-origin. For cross-origin deploys, set `CORS_ALLOW_ORIGINS` to a comma-separated list of explicit origins — wildcards are forbidden in credentialed mode.
- The bundled `rustfs` object store is dev-only — point `S3_*` at a managed/hardened S3 in production. `db` and `rustfs` have compose healthchecks; `api` and `frontend` do not.
- No background worker, mailer, or scheduler.
- Single instance per service, no replicas.

To run against managed Postgres, replace the `db` service with a `DATABASE_URL` value pointed at the managed instance — note that `docker-compose.yml` currently composes `DATABASE_URL` inline from `POSTGRES_*` vars (not from a `${DATABASE_URL}` interpolation), so you'll need to edit `docker-compose.yml` directly.

## Development

Day-to-day development against a checkout:

- **Backend** — Python 3.12 virtualenv plus `pip install -r backend/requirements-dev.txt`; run `pytest` from `backend/`. A reachable Postgres and S3 endpoint are needed or the DB-backed tests silently skip (the CI workflow wires both up as service containers).
- **Frontend** — `cd frontend && npm ci --legacy-peer-deps` (`--legacy-peer-deps` works around a known @fullcalendar peer conflict), then `npm run dev` (:3000), `npm run lint`, `npm run typecheck`.

Contribution standards — issue tracking, branch naming, conventional commits, PR review — live in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md). One rule worth knowing up front: the backend Pydantic models define the API contract, and the frontend's typed clients under `frontend/src/gen` are generated from them. After touching backend request/response models, refresh the client:

```bash
cd frontend && npm run generate:api   # exports the OpenAPI spec from the app, then runs Kubb
```

CI runs the same command: PRs fail if the committed client drifted, and a push to `main` that somehow lands stale gets an automated "regenerate API client" PR to merge.

### Product walkthrough and Storybook

The source-backed [codebase walkthrough](docs/CODEBASE.md) maps the architecture,
all implemented features, routes, roles, and user journeys. The
[Storybook guide](docs/STORYBOOK.md) documents the runnable UI catalog and its
integration limits:

```bash
cd frontend
npm run storybook          # localhost:6006; add -- --port 6016 if occupied
npm run build-storybook    # portable static site in frontend/storybook-static/
```

Storybook renders real screens/components with isolated synthetic API responses;
no backend services or clinical records are required. Start with **Start here**
and **Journeys / End to end**, then inspect role screens and clinical/primitive
states. Production behavior and API clients are unchanged.

## Project layout

```
HapuTele2.0/
├── docker-compose.yml          # db (postgres:16-alpine) + rustfs (S3) + api + frontend; api_data volume mounts /data
├── .env.example                # all runtime config (env layer)
├── config.yaml.example         # same keys for the optional YAML config layer (CONFIG_FILE)
├── backend/                    # FastAPI service
│   ├── Dockerfile              # python:3.12-slim
│   ├── entrypoint.sh           # wait-for-db → alembic upgrade → bootstrap_setup_token → app.serve (API on 8000, Kratos's internal listener on 8001)
│   ├── alembic.ini / alembic/  # migrations (0001 … 0007 at HEAD)
│   ├── requirements.txt
│   ├── requirements-dev.txt    # pytest + httpx (for backend/tests/)
│   ├── tests/                  # pytest + FastAPI TestClient (first-run setup integration tests)
│   └── app/                    # FastAPI source
│       ├── middleware/         # setup_gate (pre-init 409s), request_id
│       ├── routers/            # setup, sysadmin, accounts, auth, doctors, patients, livekit_webhook, ...
│       ├── scripts/            # bootstrap_setup_token (generate/reuse/rotate setup token)
│       └── services/           # system_config (LiveConfig cache), signature, livekit, storage (S3)
└── frontend/                   # Next.js 14 (App Router) client
    ├── Dockerfile              # node:20-alpine, three-stage standalone build
    ├── next.config.mjs         # /api/* rewrite → http://api:8000
    └── src/{app,components,lib,types}/
```
