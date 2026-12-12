"""Signing in through the real /login page, per role, and signing out
(plan §2.2, §2.4)."""
from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from screens import HOMES, home, sign_in_form, sign_in_from_start, sign_out


@pytest.mark.parametrize("role", ["sysadmin", "admin", "healthworker", "doctor"])
def test_each_role_signs_in_and_out(role: str, page: Page, request: pytest.FixtureRequest):
    person = request.getfixturevalue(role)
    sign_in_from_start(page, person.email, person.password)
    expect(page).to_have_url(home(person.role))
    expect(page.get_by_text(person.username, exact=True)).to_be_visible()
    me = page.request.get("/api/auth/me")
    assert me.ok and me.json() == {"username": person.username, "role": person.role}

    sign_out(page)
    assert page.request.get("/api/auth/me").status == 401
    # Hydra's logout ended the Kratos session too: the role's home asks for
    # a password again rather than signing straight back in.
    page.goto(HOMES[person.role])
    sign_in_form(page)
