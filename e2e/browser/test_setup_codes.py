"""An admin's setup code for a new account (plan §3.3, D25, D28): created
in the accounts screen, shown once, redeemed by its owner on /recovery."""
from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from screens import after_reloads, heading, home, set_up_account, sign_in_from_start
from stack import APP, address, password


def test_an_admin_hands_over_a_setup_code(admin, page: Page, another_browser):
    sign_in_from_start(page, admin.email, admin.password)
    expect(page).to_have_url(home("admin"))
    page.get_by_role("link", name="Health workers").click()
    expect(heading(page, "Health worker accounts.")).to_be_visible()

    email = address("healthworker")
    page.get_by_role("button", name="Add health worker").click()
    dialog = page.get_by_role("dialog", name="Add health worker")
    dialog.get_by_label("Email", exact=True).fill(email)
    dialog.get_by_label("Full name (optional)").fill("Kamala Silva")
    dialog.get_by_role("button", name="Create account").click()

    # Shown once, with the page to open, for handing over in person.
    code = dialog.get_by_label("Setup code", exact=True).inner_text()
    assert re.fullmatch(r"\d{6}", code), code
    link = dialog.get_by_text(re.compile(r"/recovery\?flow=")).inner_text()
    assert link.startswith(f"{APP}/recovery?flow="), link
    expect(dialog.get_by_text("It won’t be shown again.")).to_be_visible()
    dialog.get_by_role("button", name="Done").click()
    expect(dialog).to_be_hidden()

    row = page.get_by_role("button", name=re.compile(re.escape(email)))
    expect(row).to_contain_text("Awaiting setup")
    row.click()
    expect(page.get_by_role("button", name="Disable sign-in")).to_be_visible()
    expect(page.get_by_text(code)).to_have_count(0)

    # The new health worker, at another computer, with the code and link.
    worker = another_browser()
    secret = password()
    set_up_account(worker, link, code, email, secret)
    expect(worker).to_have_url(home("healthworker"))

    # The roster learns they've chosen a password from Kratos's webhook (§3.3).
    after_reloads(page, lambda: expect(
        page.get_by_role("button", name=re.compile(re.escape(email)))
    ).to_contain_text("Active", timeout=2_000))
