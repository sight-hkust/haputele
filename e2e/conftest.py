"""People the tests sign in as, made the way the system makes them.

The sys-admin comes from first-run setup (plan §3.8): on a fresh stack the
suite claims it with the setup token; on a stack it already claimed, the
emergency command gives the sys-admin a new setup code under a new address.
Everyone else is created through the app by an admin and chooses a password
with their setup code, so the suite can run again on the same stack.

Who claims a fresh stack: browser/test_first_run.py runs first in any run
that includes it (browser/conftest.py orders it) and claims through the
setup wizard, then hands its sys-admin over (`SYSADMIN_FROM_UI`). Otherwise
`first_run` claims over HTTP when the first test asks for a person.

The SSO tests' institutions are made here too (`clinic`), one per test.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import httpx
import pytest

import institutions
from institutions import Clinic
from people import SYSADMIN_FROM_UI, Person, create_account, create_doctor, signed_in
from stack import (
    API,
    Browser,
    Mailpit,
    address,
    compose_exec,
    is_suite_sysadmin,
    password,
    setup_state,
    setup_token,
    wait_until_ready,
)


@dataclass
class FirstRun:
    """What first-run setup looked like, for test_first_run_setup."""
    sysadmin: Person
    fresh: bool
    states: list[str] = field(default_factory=list)
    claim: dict = field(default_factory=dict)
    landed: str = ""
    token_after: int | None = None


def _claim(token: str, email: str) -> httpx.Response:
    return httpx.post(f"{API}/setup/claim", timeout=30, json={
        "token": token,
        "sysAdmin": {"email": email},
        "instituteIdentity": {
            "name": "E2E Clinic",
            "addressLines": ["1 Test Road", "Colombo 03"],
            "contactPhone": "+94 11 555 0100",
            "contactEmail": "clinic@e2e.example",
        },
        "appTimezone": "Asia/Colombo",
        "exportTimezone": "Asia/Colombo",
        "masterConsentVersion": "v1",
    })


def _emergency_code(email: str) -> tuple[str, str]:
    """`sysadmin_setup_code --email`: a new code and link for the sys-admin."""
    out = compose_exec("python", "-m", "app.scripts.sysadmin_setup_code", "--email", email)
    code = re.search(r"^\s{4}(\S+)\s*$", out, re.MULTILINE)
    link = re.search(r"^Open (\S+)", out, re.MULTILINE)
    assert code and link, out
    return code.group(1), link.group(1)


def _refuse_a_real_sysadmin() -> None:
    """The emergency command replaces the sys-admin's identity and email.
    Do that only to one an earlier run of this suite made, or when told the
    stack is a throwaway one, never to someone's dev sys-admin."""
    current = compose_exec("python", "-c", (
        "from app.database import SessionLocal\n"
        "from app.services import first_run\n"
        "print(first_run.sysadmins(SessionLocal())[0].email or '')"
    )).strip()
    if is_suite_sysadmin(current) or os.environ.get("E2E_RESET_SYSADMIN") == "1":
        return
    pytest.exit(
        f"This stack is already set up, with sys-admin {current}. The suite would replace "
        "their password and email. Run it on a fresh stack (`docker compose down -v`, "
        "or its own COMPOSE_PROJECT_NAME), or set E2E_RESET_SYSADMIN=1 if this one is a "
        "throwaway.", returncode=2,
    )


@pytest.fixture(scope="session")
def first_run(request: pytest.FixtureRequest) -> FirstRun:
    wait_until_ready()
    handed_over = request.config.stash.get(SYSADMIN_FROM_UI, None)
    if handed_over is not None:
        # The setup wizard claimed this stack earlier in the run.
        return FirstRun(sysadmin=handed_over, fresh=False)
    email, secret = address("sysadmin"), password()
    state = setup_state()
    browser = Browser()
    try:
        if state == "unclaimed":
            token = setup_token()
            r = _claim(token, email)
            assert r.status_code == 201, r.text
            claim = r.json()
            # Null when Kratos couldn't issue the code; the claim still stands.
            assert claim.get("setup"), claim
            run = FirstRun(
                sysadmin=Person(email, secret, claim["username"], "sys-admin"),
                fresh=True, states=[state, setup_state()], claim=claim,
            )
            browser.redeem_setup_code(claim["setup"]["link"], claim["setup"]["code"], secret)
            run.landed = browser.sign_in(email, secret).url
            run.states.append(setup_state())
            run.token_after = httpx.post(
                f"{API}/setup/verify-token", json={"token": token}, timeout=10,
            ).status_code
            return run
        _refuse_a_real_sysadmin()
        code, link = _emergency_code(email)
        browser.redeem_setup_code(link, code, secret)
        landed = browser.sign_in(email, secret).url
        me = browser.me()
        assert me.status_code == 200, me.text
        return FirstRun(
            sysadmin=Person(email, secret, me.json()["username"], "sys-admin"),
            fresh=False, landed=landed,
        )
    finally:
        browser.close()


@pytest.fixture(scope="session")
def sysadmin(first_run: FirstRun) -> Person:
    return first_run.sysadmin


@pytest.fixture
def mail():
    inbox = Mailpit()
    yield inbox
    inbox.close()


@pytest.fixture
def browsers():
    """New browsers on demand, closed after the test."""
    made: list[Browser] = []

    def make() -> Browser:
        made.append(Browser())
        return made[-1]

    yield make
    for b in made:
        b.close()


@pytest.fixture(scope="session")
def admin(first_run: FirstRun) -> Person:
    b, inbox = Browser(), Mailpit()
    try:
        assert b.sign_in(first_run.sysadmin.email, first_run.sysadmin.password).error is None
        return create_account(b, "admin", inbox)
    finally:
        b.close()
        inbox.close()


@pytest.fixture
def healthworker(admin: Person, browsers, mail) -> Person:
    """A fresh one per test: tests disable it and change its password."""
    return create_account(signed_in(browsers, admin), "healthworker", mail)


@pytest.fixture(scope="session")
def doctor(admin: Person) -> Person:
    """An approved doctor, made by the admin with the whole profile."""
    b = Browser()
    try:
        assert b.sign_in(admin.email, admin.password).error is None
        return create_doctor(b)
    finally:
        b.close()


@pytest.fixture(scope="session")
def sso(first_run: FirstRun) -> None:
    """The stack offers sign-in with the mock IdP (docker-compose.sso.yml).
    Without it the SSO tests skip, or fail where E2E_SSO=1 (CI)."""
    if not institutions.sso_offered():
        why = ("Kratos doesn't offer the `dev-clinic` provider: start the stack with "
               "docker-compose.sso.yml (docs/E2E.md)")
        if os.environ.get("E2E_SSO") == "1":
            pytest.fail(why)
        pytest.skip(why)
    institutions.wait_for_idp()


@pytest.fixture
def clinic(sso, sysadmin: Person, browsers):
    """An institution of the test's own, with the mock IdP as its provider,
    removed afterwards."""
    made = institutions.create(signed_in(browsers, sysadmin))
    yield made
    institutions.remove(made.ops, made.id, made.domain)


@pytest.fixture
def clinic_worker(clinic: Clinic, mail: Mailpit) -> Person:
    """A health worker at `clinic`, with a password and nothing linked."""
    return clinic.member(mail)
