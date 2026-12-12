# End-to-end tests (`e2e/`)

Tests that run against the real stack: Postgres, rustfs, Kratos, Hydra,
Mailpit and the api, as `docker-compose.yml` starts them. Nothing is faked
(plan §5.4, `docs/ory-auth-migration.md`). CI runs them in
`.github/workflows/e2e.yml`.

```
e2e/
├── stack.py       # a browser (cookie jar), Mailpit, the operator's commands
├── people.py      # accounts made through the app, with their setup codes
├── conftest.py    # the sys-admin from first-run setup, an admin, health workers
└── contract/      # sign-in through Hydra and Kratos over HTTP
```

## Running them

```sh
export SMTP_URL=smtp://mailpit:1025 FRONTEND_BASE_URL=http://localhost:3000
docker compose --profile ory up -d --build --wait \
  db rustfs kratos hydra mailpit api identity-reconcile
docker compose --profile ory run --rm hydra-client   # registers the app with Hydra
pip install -r e2e/requirements.txt
cd e2e && pytest
```

- `SMTP_URL` sends the api's mail, Kratos's recovery codes included, to
  Mailpit, where the tests read it. `FRONTEND_BASE_URL` lets the api email
  setup codes.
- **No frontend is needed** for `contract/`. The tests do the login page's
  part by calling Kratos, and send `http://localhost:3000/api/*` to the api
  the way the Next rewrite does.
- **Run them again on the same stack** if you like: every run uses new
  addresses. On a stack that's already set up, the sys-admin gets a new
  setup code from the emergency command (`sysadmin_setup_code`), and
  `test_first_run_setup` is skipped. Start from `docker compose down -v` to
  run that one too.
- **They won't take over your dev sys-admin.** The emergency command
  replaces the sys-admin's password and email, so the suite does it only to
  a generated `sysadmin+<six hex digits>-<number>@e2e.example` address, and stops
  otherwise. Set `E2E_RESET_SYSADMIN=1` to allow it on a throwaway stack.
- To keep your dev data apart, give the stack its own project:
  `export COMPOSE_PROJECT_NAME=haputele-e2e` before both commands.

The tests reach the api container with `docker compose exec` for the two
things only an operator on the server can do: read the setup token and run
the emergency command. Set `E2E_SETUP_TOKEN` to skip the first, and
`E2E_COMPOSE` if your compose command differs.
