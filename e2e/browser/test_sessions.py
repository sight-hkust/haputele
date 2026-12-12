"""Sessions ended from elsewhere (plan §2.3, §3.3): an admin disabling an
account, and a password change signing out the person's other browsers."""
from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from screens import (
    after_reloads,
    choose_password,
    home,
    sign_in,
    sign_in_form,
    sign_in_from_start,
)
from stack import APP, password


def test_a_disabled_account_is_signed_out_mid_session(admin, healthworker, page: Page,
                                                      another_browser):
    sign_in_from_start(page, healthworker.email, healthworker.password)
    expect(page).to_have_url(home("healthworker"))

    # Their admin disables them, from another computer.
    manager = another_browser()
    sign_in_from_start(manager, admin.email, admin.password)
    manager.get_by_role("link", name="Health workers").click()
    manager.get_by_role("button", name=re.compile(re.escape(healthworker.email))).click()
    manager.get_by_role("button", name="Disable sign-in").click()
    expect(manager.get_by_role("button", name="Enable sign-in")).to_be_visible()

    # The health worker's next step: the page's API call is refused, which
    # sends them to sign in. Kratos's session went with the account, so it's
    # the form, not a silent sign-in, and the password gets them nowhere.
    page.get_by_role("link", name="Patients").click()
    sign_in_form(page)
    assert page.request.get("/api/auth/me").status == 401
    sign_in(page, healthworker.email, healthworker.password)
    expect(page.get_by_text(
        "This account has been disabled. Contact your system administrator to re-enable it."
    )).to_be_visible()
    expect(page).to_have_url(re.compile(re.escape(f"{APP}/login?flow=")))
    assert page.request.get("/api/auth/me").status == 401


def test_a_password_change_signs_out_other_browsers(healthworker, page: Page, another_browser):
    elsewhere = another_browser()
    sign_in_from_start(elsewhere, healthworker.email, healthworker.password)
    expect(elsewhere).to_have_url(home("healthworker"))
    sign_in_from_start(page, healthworker.email, healthworker.password)
    expect(page).to_have_url(home("healthworker"))

    new = password()
    page.get_by_role("link", name="Account security").click()
    choose_password(page, new)
    expect(page.get_by_text(
        "Other devices signed in to this account have been signed out."
    )).to_be_visible()

    # The other browser is signed out of the app at its next step (Kratos's
    # webhook bumps the session version, §2.3) and out of Kratos (its
    # revoke_active_sessions hook): the next page asks for a password.
    after_reloads(elsewhere, lambda: expect(elsewhere).to_have_url(
        re.compile(re.escape(f"{APP}/login?flow=")), timeout=3_000))
    sign_in_form(elsewhere)
    sign_in(elsewhere, healthworker.email, healthworker.password)
    expect(elsewhere.get_by_text("Incorrect email or password. Try again.")).to_be_visible()
    sign_in(elsewhere, healthworker.email, new)
    expect(elsewhere).to_have_url(home("healthworker"))

    # This browser carries on.
    page.get_by_role("link", name="Back to your dashboard").click()
    expect(page).to_have_url(home("healthworker"))
