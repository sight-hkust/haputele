"""The sign-in screens as a person uses them: /login, /recovery, /settings
(plan §5.3), and an institution's sign-in page (§9.3). Each helper waits
for the screen it expects, so a test reads as the steps a person takes.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable

from playwright.sync_api import Page, expect

from stack import APP, MOCK_IDP, SSO_PROVIDER

# Where each role lands after signing in (frontend/src/lib/auth.tsx).
HOMES = {
    "sys-admin": "/sysadmin",
    "admin": "/admin",
    "healthworker": "/healthworker/appointments",
    "doctor": "/doctor",
}


def at(path: str) -> re.Pattern[str]:
    """The URL of an app page, ignoring its query."""
    return re.compile(re.escape(f"{APP}{path}") + r"(\?.*)?$")


def home(role: str) -> re.Pattern[str]:
    return at(HOMES[role])


def heading(page: Page, name: str):
    return page.get_by_role("heading", name=name, exact=True)


def sign_in_form(page: Page) -> None:
    """Kratos's login form on /login, for a sign-in Hydra started."""
    expect(heading(page, "Welcome back to HapuTele.")).to_be_visible()
    expect(page).to_have_url(re.compile(re.escape(f"{APP}/login?flow=")))


def sign_in(page: Page, email: str, secret: str) -> None:
    """Fill the sign-in form that's on screen."""
    sign_in_form(page)
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password", exact=True).fill(secret)
    page.get_by_role("button", name="Sign in", exact=True).click()


def sign_in_from_start(page: Page, email: str, secret: str, path: str = "/login") -> None:
    page.goto(path)
    sign_in(page, email, secret)


def confirm_password(page: Page, email: str, secret: str) -> None:
    """Kratos's refresh form ("Welcome back."): this browser has a Kratos
    session that Hydra doesn't remember, as after a setup or recovery code,
    so Kratos asks its owner for the password once (§2.3)."""
    expect(heading(page, "Welcome back.")).to_be_visible()
    expect(page.get_by_text(email)).to_be_visible()
    page.get_by_label("Password", exact=True).fill(secret)
    page.get_by_role("button", name="Sign in", exact=True).click()


def institution_sign_in(page: Page, subject: str, email: str) -> None:
    """The institution's sign-in page: the mock IdP's (docker-compose.sso.yml),
    which takes any user as the subject, with whatever claims it's given."""
    expect(page).to_have_url(re.compile(re.escape(f"{MOCK_IDP}/{SSO_PROVIDER}/authorize?")))
    page.get_by_placeholder("Enter any user/subject").fill(subject)
    page.get_by_placeholder("Optional claims JSON value").fill(json.dumps({"email": email}))
    page.get_by_role("button", name="Sign-in").click()


def sign_out(page: Page) -> None:
    """The topbar's "Sign out": Hydra's logout, back to a blank sign-in."""
    page.get_by_role("button", name="Sign out").click()
    sign_in_form(page)
    expect(page.get_by_label("Email")).to_be_empty()


def enter_setup_code(page: Page, code: str | None = None) -> None:
    """A setup code's `/recovery?flow=` page: the code, then on to choosing a
    password. With no `code`, the page has it filled in already (handed over
    in this tab by the setup wizard or doctor onboarding)."""
    expect(heading(page, "Set up your password")).to_be_visible()
    field = page.get_by_label("6-digit code")
    if code is None:
        expect(field).not_to_be_empty()
    else:
        field.fill(code)
    page.get_by_role("button", name="Continue").click()


def choose_password(page: Page, secret: str) -> None:
    """Kratos's settings flow on /settings, which a code leads to."""
    expect(heading(page, "Change your password")).to_be_visible()
    page.get_by_label("Password", exact=True).fill(secret)
    page.get_by_role("button", name="Save").click()
    expect(heading(page, "Password saved")).to_be_visible()


def set_up_account(page: Page, link: str, code: str | None, email: str, secret: str) -> None:
    """From a setup link to signed in: the code, a password, then "Continue
    to sign in", which asks for the new password once."""
    page.goto(link)
    enter_setup_code(page, code)
    choose_password(page, secret)
    page.get_by_role("link", name="Continue to sign in").click()
    confirm_password(page, email, secret)


def after_reloads(page: Page, check: Callable[[], None], timeout: float = 30) -> None:
    """Reload until `check` passes, for what the app learns asynchronously,
    like Kratos's webhooks (§5.1, D26). `check` should expect briefly."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            check()
            return
        except AssertionError:
            if time.monotonic() > deadline:
                raise
            page.reload()
