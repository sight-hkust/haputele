"""Accounts the tests sign in as, made through the app (plan §3.3).

An admin creates the account; its owner redeems the setup code, shown or
emailed, and chooses a password in Kratos.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from stack import APP, Browser, Mailpit, address, password


@dataclass
class Person:
    email: str
    password: str
    username: str
    role: str


def signed_in(make, person: Person) -> Browser:
    b = make()
    landed = b.sign_in(person.email, person.password)
    assert landed.url.startswith(APP) and landed.error is None, landed
    return b


def create_account(creator: Browser, role: str, mail: Mailpit, *, by_email: bool = False) -> Person:
    """An admin creates the account; its owner redeems the setup code."""
    email, secret = address(role), password()
    r = creator.api("POST", "/accounts", json={
        "email": email, "role": role, "emailSetupCode": by_email,
    })
    assert r.status_code == 201, r.text
    body = r.json()
    owner = Browser()
    try:
        if by_email:
            assert body["setup"]["delivery"] == "emailed", body
            text = mail.wait_for(email)["Text"]
            link = re.search(r"\S*/recovery\?flow=[\w-]+", text)
            code = re.search(r"\b(\d{6})\b", text)
            assert link and code, text
            owner.redeem_setup_code(link.group(0), code.group(1), secret)
        else:
            assert body["setup"]["delivery"] == "shown", body
            owner.redeem_setup_code(body["setup"]["link"], body["setup"]["code"], secret)
    finally:
        owner.close()
    return Person(email, secret, body["username"], role)
