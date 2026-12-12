# End-to-end tests (`e2e/`)

Tests that run against the real stack: Postgres, rustfs, Kratos, Hydra,
Mailpit and the api, as `docker-compose.yml` starts them, and the frontend
for the browser tests. Nothing is faked (plan §5.4,
`docs/ory-auth-migration.md`). CI runs them in `.github/workflows/e2e.yml`,
one job per suite.

```
e2e/
├── stack.py       # a browser (cookie jar), Mailpit, the operator's commands
├── people.py      # accounts made through the app, with their setup codes
├── conftest.py    # the sys-admin from first-run setup, an admin, health workers, a doctor
├── contract/      # sign-in through Hydra and Kratos over HTTP
└── browser/       # Playwright through the real pages
    ├── screens.py # /login, /recovery and /settings as a person uses them
    └── test_*.py
```

## Running them

```sh
export SMTP_URL=smtp://mailpit:1025 FRONTEND_BASE_URL=http://localhost:3000
export NEXT_PUBLIC_KRATOS_PUBLIC_URL=http://localhost:4433   # for the frontend's build
docker compose --profile ory up -d --build --wait \
  db rustfs kratos hydra mailpit api identity-reconcile frontend
docker compose --profile ory run --rm hydra-client   # registers the app with Hydra
pip install -r e2e/requirements.txt
python -m playwright install chromium                 # once; CI adds --with-deps
cd e2e
pytest contract   # or: pytest browser, or pytest for both
```

- `SMTP_URL` sends the api's mail, Kratos's recovery codes included, to
  Mailpit, where the tests read it. `FRONTEND_BASE_URL` lets the api email
  setup codes.
- **No frontend is needed** for `contract/`: leave `frontend` off the `up`
  line. The tests do the login page's part by calling Kratos, and send
  `http://localhost:3000/api/*` to the api the way the Next rewrite does.
- **`browser/` needs the frontend** at `http://localhost:3000`, built with
  `NEXT_PUBLIC_KRATOS_PUBLIC_URL`, which Next inlines into the bundle: the
  pages call Kratos at `http://localhost:4433` (in production, Caddy serves
  it on the app's origin). Leave `NEXT_PUBLIC_API_URL` empty, so the pages
  reach the api through the Next rewrite. The tests make the people they
  need over HTTP, as `contract/` does, and use the pages only for what each
  test is about.
- **Debugging a browser test:** `pytest browser -k recovery --headed
  --slowmo 500` watches it, and `--tracing retain-on-failure --output
  test-results` keeps a trace of each failed test; open one with `python -m
  playwright show-trace test-results/<test>/trace.zip`. CI uploads them as
  the `playwright-traces` artifact.
- **Run them again on the same stack** if you like: every run uses new
  addresses. On a stack that's already set up, the sys-admin gets a new
  setup code from the emergency command (`sysadmin_setup_code`), and the
  first-run tests are skipped. Start from `docker compose down -v` to run
  those too.
- **Who claims a fresh stack.** `browser/test_first_run.py` claims it
  through the setup wizard, and runs before every other test in any run that
  includes it, so it gets the stack unclaimed; it then hands its sys-admin
  to the other tests. Without it (`pytest contract`), the first test that
  needs a person claims the stack over HTTP, and
  `contract/`'s `test_first_run_setup` checks that.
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
