"""First-run setup in the browser (plan §3.8, D29): the setup token names
the sys-admin in the wizard, who chooses a password with the setup code it
shows, signs in through Kratos, and lands on the getting-started checklist.

It needs a stack nobody has claimed, so it runs first (browser/conftest.py)
and hands its sys-admin to the session's `first_run` fixture. On a stack
that's already set up it's skipped: start from `docker compose down -v`.
"""
from __future__ import annotations

import re

import httpx
import pytest
from playwright.sync_api import Page, expect

from people import SYSADMIN_FROM_UI, Person
from screens import choose_password, confirm_password, enter_setup_code, heading, home
from stack import API, address, password, setup_state, setup_token


@pytest.mark.claims_stack
def test_first_run_setup_in_the_wizard(page: Page, request: pytest.FixtureRequest):
    if setup_state() != "unclaimed":
        pytest.skip("the stack was claimed before this test; start from `docker compose down -v`")
    token = setup_token()
    email, secret = address("sysadmin"), password()

    # Every page sends a visitor to the wizard until setup is done.
    page.goto("/")
    expect(heading(page, "Welcome to HapuTele.")).to_be_visible()
    page.get_by_label("Setup token").fill(token)
    page.get_by_role("button", name="Verify token").click()

    expect(heading(page, "Configure your clinic.")).to_be_visible()
    page.get_by_label("Sign-in email").fill(email)
    page.get_by_label("Institute name").fill("E2E Clinic")
    page.get_by_placeholder("Address line").fill("1 Test Road, Colombo 03")
    page.get_by_label("Contact phone").fill("+94 11 555 0100")
    page.get_by_label("Contact email").fill("clinic@e2e.example")
    page.get_by_role("button", name="Set up the system").click()

    # The setup code, shown once and never emailed (D25)…
    expect(heading(page, "Choose your password.")).to_be_visible()
    expect(page.get_by_text(f"Setup code for {email}")).to_be_visible()
    code = page.get_by_label("Setup code", exact=True).inner_text()
    assert re.fullmatch(r"\d{6}", code), code
    assert setup_state() == "claimed"
    # …and handed to the recovery page in this tab, already filled in.
    page.get_by_role("link", name="Choose your password").click()
    expect(page.get_by_label("6-digit code")).to_have_value(code)
    enter_setup_code(page)
    choose_password(page, secret)

    # Signing in through Kratos completes setup.
    page.get_by_role("link", name="Continue to sign in").click()
    confirm_password(page, email, secret)
    expect(page).to_have_url(home("sys-admin"))
    me = page.request.get("/api/auth/me").json()
    assert me["role"] == "sys-admin"
    request.config.stash[SYSADMIN_FROM_UI] = Person(email, secret, me["username"], "sys-admin")
    assert setup_state() == "ready"
    r = httpx.post(f"{API}/setup/verify-token", json={"token": token}, timeout=10)
    assert r.status_code == 409, r.text

    # The rest of what the old wizard did is a checklist on the home screen.
    # Institutions (#261) are optional, so they don't count towards "to go".
    checklist = page.get_by_role("region", name="Getting started")
    expect(checklist).to_contain_text("2 to go")
    steps = checklist.get_by_role("listitem")
    expect(steps).to_have_text([
        re.compile(r"^Choose your password and sign in \(done\)"),
        re.compile(r"^Add an admin \(to do\)"),
        re.compile(r"^Add a health worker \(to do\)"),
        re.compile(r"^Connect institutions \(optional\) \(to do\)"),
    ])
    steps.nth(1).get_by_role("link", name="Accounts").click()
    expect(heading(page, "Account management.")).to_be_visible()

    # The wizard is closed: /setup goes to sign-in, which is silent now.
    page.goto("/setup")
    expect(page).to_have_url(home("sys-admin"))
