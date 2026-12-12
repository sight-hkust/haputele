# End-to-end tests (`e2e/`)

Tests that run against the real stack: Postgres, rustfs, Kratos, Hydra,
Mailpit and the api, as `docker-compose.yml` starts them, the mock
institution IdP from `docker-compose.sso.yml`, and the frontend for the
browser tests. Nothing is faked (plan §5.4, `docs/ory-auth-migration.md`).
CI runs them in `.github/workflows/e2e.yml`, one job per suite.

```
e2e/
├── stack.py         # a browser (cookie jar), Mailpit, the mock IdP, the operator's commands
├── people.py        # accounts made through the app, with their setup codes
├── institutions.py  # institutions with the mock IdP as their provider, for the SSO tests
├── conftest.py      # the sys-admin from first-run setup, an admin, health workers, a doctor, institutions
├── contract/        # sign-in through Hydra and Kratos over HTTP
│   ├── test_ory_flow.py
│   └── test_sso_flow.py  # signing in with an institution
└── browser/         # Playwright through the real pages
    ├── screens.py   # /login, /recovery, /settings and the IdP's page as a person uses them
    └── test_*.py    # test_sso.py: signing in with an institution
```

## Running them

```sh
export SMTP_URL=smtp://mailpit:1025 FRONTEND_BASE_URL=http://localhost:3000
export NEXT_PUBLIC_KRATOS_PUBLIC_URL=http://localhost:4433   # for the frontend's build
export E2E_COMPOSE="docker compose -f docker-compose.yml -f docker-compose.sso.yml --profile ory"
$E2E_COMPOSE up -d --build --wait \
  db rustfs kratos hydra mailpit api identity-reconcile mock-idp frontend
$E2E_COMPOSE run --rm hydra-client   # registers the app with Hydra
pip install -r e2e/requirements.txt
python -m playwright install chromium   # once; CI adds --with-deps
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
- **Name a new test file differently from every file in the other
  suite**: pytest imports them by name, so `pytest` with both suites stops
  at a second `test_sso.py` (hence `contract/test_sso_flow.py`).
- To keep your dev data apart, give the stack its own project:
  `export COMPOSE_PROJECT_NAME=haputele-e2e` before both commands.

The tests reach the api container with `docker compose exec` for what only
an operator on the server can do: read the setup token, run the emergency
command, and read the audit trail (`auth_events`, which no API serves) for
the SSO tests. Set `E2E_SETUP_TOKEN` to skip the first, and `E2E_COMPOSE`
to the compose command the stack was started with (the default,
`docker compose --profile ory`, is the stack without SSO).

## Institutional SSO

`docker-compose.sso.yml` turns on Kratos's OIDC method with one provider,
`dev-clinic`, which is `navikt/mock-oauth2-server` at
`http://localhost:8090/dev-clinic` (see the README's Ory section). Its
sign-in page takes any username as the subject and any claims; the tests
sign in as a new subject each time, with the account's email as the
`email` claim.

- **CI** starts both jobs with the override (`E2E_COMPOSE` in `e2e.yml`)
  and sets `E2E_SSO=1`, so the SSO tests fail rather than skip if Kratos
  doesn't offer `dev-clinic`. Every other test runs the same with it as
  without: their accounts are at `@e2e.example`, which no institution has,
  so /login offers them no institution (only the quiet "Sign in with your
  institution" link) and /settings shows them no institution panel.
- **Locally**, start the stack as above. Without the override the SSO tests
  skip, saying why. To run only them: `pytest -k sso`. Port 8090 is fixed:
  `ory/kratos/kratos.yml` names `http://localhost:8090`, and the browser
  and Kratos must reach the IdP at the same URL.
- **Each test makes its own institution** (`clinic`, `institutions.py`): a
  new name, the domain `clinic-<run>-<n>.e2e.example`, the provider
  `dev-clinic`, and a health worker there made by the sys-admin. A
  provider belongs to one institution at most (D20), so the fixture moves
  the institution's accounts to none and deletes it afterwards, and the SSO
  tests can't run in parallel on one stack. One an interrupted run left
  behind is removed only if its generated name and domain match and
  `dev-clinic` is its only provider. Cleanup checks every member's generated
  email against the same run ID before moving anyone. A mismatch stops the test.
- **What they cover** (plan §9.3, §9.4): `contract/test_sso_flow.py`
  checks discovery by domain (an address is refused), an unlinked SSO login
  (back to the login flow with 4000001, nothing created), linking through
  Kratos's settings flow and then signing in through Hydra (`amr` `oidc`,
  the link accepted), `sso_required` (password sessions ended, a password
  refused, SSO still signing in), a link swapped with only the password
  (`sso_link_unrecognised`), and "Reset institution sign-in" (links gone,
  sessions ended, then `sso_link_needed` and a fresh link accepted).
  `browser/test_sso.py` checks "Continue with <institution>" from a typed
  address, the guidance after an unlinked login, a linked account's
  `sso_required` refusal and retry, signing in through the IdP, "Link
  <institution>" in Account security, and the `sso_link_needed` path:
  "Link your account", the password again, the link, and "Continue with
  <institution>" to the page the person was going to.
