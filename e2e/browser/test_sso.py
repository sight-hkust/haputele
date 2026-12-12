"""Signing in with an institution through the real pages (plan §9.3, #264):
/login finding the institution from the email, its sign-in page (the mock
IdP's, docker-compose.sso.yml), linking from Account security, and the way
back in for an account whose institution requires its sign-in before it
has linked. Without the override these tests skip (docs/E2E.md).
"""
from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from institutions import link_and_accept
from people import signed_in
from screens import (
    at,
    heading,
    home,
    institution_sign_in,
    sign_in,
    sign_in_form,
    sign_in_from_start,
)
from stack import APP, SSO_PROVIDER, address, audit, identity_id, oidc_links, query, unique


def continue_with(page: Page, name: str):
    return page.get_by_role("button", name=f"Continue with {name}", exact=True)


def test_an_address_at_the_institution_offers_it(clinic, page: Page):
    page.goto("/login")
    sign_in_form(page)
    # Asked about the domain only, once the email settles.
    with page.expect_request(lambda r: "/api/auth/sso/discover?" in r.url) as asked:
        page.get_by_label("Email").fill(address("someone", clinic.domain))
    assert query(asked.value.url) == {"domain": clinic.domain}
    expect(continue_with(page, clinic.name)).to_be_visible()

    # An address anywhere else: only the list to choose from.
    page.get_by_label("Email").fill(address("someone"))
    expect(page.get_by_role("button", name="Sign in with your institution")).to_be_visible()
    expect(continue_with(page, clinic.name)).to_be_hidden()


def test_signing_in_with_the_institution(clinic, clinic_worker, browsers, page: Page):
    person, subject = clinic_worker, unique("someone")
    # Linked over HTTP: only the sign-in goes through the pages here.
    assert signed_in(browsers, person).link(subject, email=person.email)["state"] == "success"

    page.goto("/login")
    sign_in_form(page)
    page.get_by_label("Email").fill(person.email)
    continue_with(page, clinic.name).click()
    institution_sign_in(page, subject, person.email)
    expect(page).to_have_url(home("healthworker"))
    expect(page.get_by_text(person.username, exact=True)).to_be_visible()
    me = page.request.get("/api/auth/me")
    assert me.ok and me.json() == {"username": person.username, "role": "healthworker"}


def test_an_unlinked_sign_in_explains_how_to_link(clinic, clinic_worker, page: Page):
    page.goto("/login")
    sign_in_form(page)
    page.get_by_label("Email").fill(clinic_worker.email)
    continue_with(page, clinic.name).click()
    institution_sign_in(page, unique("stranger"), address("stranger", clinic.domain))

    expect(page.get_by_text(
        "Your institution account isn't linked yet. Sign in with your email and password, "
        "then link it under Account security, or ask your administrator.", exact=True,
    )).to_be_visible()
    sign_in_form(page)
    assert page.request.get("/api/auth/me").status == 401


def test_a_linked_account_must_use_required_sso(clinic, clinic_worker, browsers, page: Page):
    person = clinic_worker
    subject = link_and_accept(browsers, person)
    clinic.require_sso()
    sign_in_from_start(page, person.email, person.password)

    expect(heading(page, "Sign in with your institution")).to_be_visible()
    assert query(page.url)["error"] == "sso_required"
    assert query(page.url)["institution"] == clinic.slug
    assert page.request.get("/api/auth/me").status == 401

    page.get_by_role("button", name="Sign in again").click()
    sign_in_form(page)
    continue_with(page, clinic.name).click()
    institution_sign_in(page, subject, person.email)
    expect(page).to_have_url(home("healthworker"))
    me = page.request.get("/api/auth/me")
    assert me.ok and me.json()["username"] == person.username


def test_linking_from_account_security(clinic, clinic_worker, page: Page):
    person, subject = clinic_worker, unique("someone")
    sign_in_from_start(page, person.email, person.password)
    expect(page).to_have_url(home("healthworker"))
    page.get_by_role("link", name="Account security").click()

    expect(heading(page, "How you sign in")).to_be_visible()
    expect(page.get_by_text(
        f"Link your {clinic.name} account to sign in with it instead of your password."
    )).to_be_visible()
    page.get_by_role("button", name=f"Link {clinic.name}", exact=True).click()
    institution_sign_in(page, subject, person.email)

    expect(page).to_have_url(at("/settings"))
    expect(page.get_by_text(f"{clinic.name} linked.", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name=f"Unlink {clinic.name}", exact=True)).to_be_visible()
    expect(heading(page, "Password saved")).to_be_hidden()
    assert oidc_links(identity_id(person.email)) == [f"{SSO_PROVIDER}:{subject}"]


def test_linking_when_the_institution_requires_it(clinic, clinic_worker, page: Page):
    """`sso_link_needed`: the password is right, but the account must link
    its institution account first. The page asks for the password again,
    links, and signs in with the institution, to the page it was going to
    (§9.3)."""
    person, subject = clinic_worker, unique("someone")
    clinic.require_sso()

    page.goto("/login?next=/healthworker/patients")
    sign_in(page, person.email, person.password)
    expect(heading(page, f"Link your {clinic.name} account to continue")).to_be_visible()
    expect(page).to_have_url(re.compile(re.escape(f"{APP}/login?error=sso_link_needed&")))
    assert page.request.get("/api/auth/me").status == 401

    page.get_by_role("link", name="Link your account").click()
    expect(heading(page, f"Link your {clinic.name} account")).to_be_visible()
    expect(page.get_by_text(f"Enter your password to link {clinic.name}.")).to_be_visible()
    # Only the password: the institution account isn't linked yet.
    expect(page.get_by_role("button", name="Sign in with your institution")).to_be_hidden()
    page.get_by_label("Email").fill(person.email)
    page.get_by_label("Password", exact=True).fill(person.password)
    page.get_by_role("button", name="Sign in", exact=True).click()

    # Account security goes straight on to the institution to link.
    institution_sign_in(page, subject, person.email)
    expect(page.get_by_text(f"{clinic.name} linked.", exact=True)).to_be_visible()
    continue_with(page, clinic.name).click()

    # A new sign-in, offering the institution before any email is typed.
    sign_in_form(page)
    continue_with(page, clinic.name).click()
    institution_sign_in(page, subject, person.email)
    expect(page).to_have_url(at("/healthworker/patients"))
    me = page.request.get("/api/auth/me")
    assert me.ok and me.json()["username"] == person.username
    trail = audit(person.username)
    assert trail.sso_links == [f"{SSO_PROVIDER}:{subject}"]
    assert trail.of("sign_in_refused")[-1]["reason"] == "sso_link_needed"
    assert trail.of("signed_in")[-1]["detail"] == {"amr": ["oidc"]}
