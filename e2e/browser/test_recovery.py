"""Forgot password: a code by email, through /recovery (plan §3.3, §3.5).
Kratos decides to send it, the api delivers it, Mailpit catches it."""
from __future__ import annotations

import time

from playwright.sync_api import Page, expect

from screens import (
    choose_password,
    confirm_password,
    heading,
    home,
    sign_in,
    sign_in_form,
    sign_in_from_start,
)
from stack import password


def test_recovery_by_email_then_sign_in(healthworker, page: Page, another_browser, mail):
    page.goto("/login")
    sign_in_form(page)
    page.get_by_role("link", name="Reset it").click()
    expect(heading(page, "Reset your password")).to_be_visible()
    since = time.time()
    page.get_by_label("Email").fill(healthworker.email)
    page.get_by_role("button", name="Continue").click()

    expect(heading(page, "Check your email")).to_be_visible()
    page.get_by_label("6-digit code").fill(mail.code_for(healthworker.email, since=since))
    page.get_by_role("button", name="Continue").click()

    new = password()
    choose_password(page, new)
    page.get_by_role("link", name="Continue to sign in").click()
    confirm_password(page, healthworker.email, new)
    expect(page).to_have_url(home("healthworker"))

    # The old password is gone.
    elsewhere = another_browser()
    sign_in_from_start(elsewhere, healthworker.email, healthworker.password)
    expect(elsewhere.get_by_text("Incorrect email or password. Try again.")).to_be_visible()
    sign_in(elsewhere, healthworker.email, new)
    expect(elsewhere).to_have_url(home("healthworker"))
