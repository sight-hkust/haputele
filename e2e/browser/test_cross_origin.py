"""A page on another origin can't make a signed-in admin's browser write to
the API (plan §2.5).

The attacker's page is served by `page.route`, so no server runs for it. It
auto-submits a form to POST /api/accounts. A form can't send JSON, so it
sends JSON-shaped text/plain, the closest it gets; the API refuses before
reading the body either way.
"""
from __future__ import annotations

import html
import json

import pytest
from playwright.sync_api import Page, expect

from screens import home, sign_in_from_start
from stack import APP, address

ATTACK = """<!doctype html>
<title>Win a prize</title>
<form method="post" action="{action}" enctype="text/plain">
  <input type="hidden" name="{name}" value="{value}">
</form>
<script>document.forms[0].submit()</script>
"""


def _attack_page(victim: str) -> str:
    # text/plain sends `name=value`: this makes the body
    # {"email": victim, "role": "healthworker", "x": "="}, an account the
    # admin may create.
    body = json.dumps({"email": victim, "role": "healthworker", "x": ""})
    name, value = body[:-2], body[-2:]
    return ATTACK.format(action=f"{APP}/api/accounts", name=html.escape(name),
                         value=html.escape(value))


@pytest.mark.parametrize(("attacker", "refusal"), [
    # Another site: SameSite=Lax keeps the session cookie off a cross-site
    # POST, so the API sees nobody signed in.
    pytest.param("http://evil.test", (401, "missing_token"), id="another-site"),
    # Another port of localhost is the same site, as Kratos is in dev, so
    # the cookies go along: the Origin check refuses it.
    pytest.param("http://localhost:4999", (403, "csrf_failed"), id="same-site"),
])
def test_a_cross_origin_post_has_no_effect(attacker: str, refusal: tuple[int, str], admin,
                                           page: Page):
    sign_in_from_start(page, admin.email, admin.password)
    expect(page).to_have_url(home("admin"))

    victim = address("planted")
    page.route(f"{attacker}/", lambda route: route.fulfill(
        content_type="text/html", body=_attack_page(victim)))
    with page.expect_response(f"{APP}/api/accounts") as answered:
        page.goto(f"{attacker}/")
    response = answered.value
    assert response.request.method == "POST"
    assert (response.status, response.json()["detail"]["error"]) == refusal

    # Nothing was made, and the admin is still signed in.
    roster = page.request.get(f"{APP}/api/accounts")
    assert roster.ok, roster.text()
    assert victim not in [row["email"] for row in roster.json()]
    assert page.request.get(f"{APP}/api/auth/me").ok
