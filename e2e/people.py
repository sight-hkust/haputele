"""Accounts the tests sign in as, made through the app (plan §3.3).

An admin creates the account; its owner redeems the setup code, shown or
emailed, and chooses a password in Kratos.
"""
from __future__ import annotations

import base64
import re
import struct
import zlib
from dataclasses import dataclass

import pytest

from stack import APP, Browser, Mailpit, address, password


@dataclass
class Person:
    email: str
    password: str
    username: str
    role: str


# browser/test_first_run.py claims a fresh stack through the setup wizard and
# leaves its sys-admin here, so the session's `first_run` fixture uses that
# sys-admin instead of claiming the stack over HTTP (conftest.py).
SYSADMIN_FROM_UI = pytest.StashKey[Person]()


def signed_in(make, person: Person) -> Browser:
    b = make()
    landed = b.sign_in(person.email, person.password)
    assert landed.url.startswith(APP) and landed.error is None, landed
    return b


def create_account(creator: Browser, role: str, mail: Mailpit, *, by_email: bool = False,
                   email: str | None = None) -> Person:
    """An admin creates the account; its owner redeems the setup code. An
    `email` at an institution's domain places the account there (§9.4)."""
    email, secret = email or address(role), password()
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


def create_doctor(creator: Browser) -> Person:
    """The admin's manual path (`POST /doctors`): an approved doctor with
    the whole §1.7 profile, whose setup code is shown and redeemed."""
    email, secret = address("doctor"), password()
    r = creator.api("POST", "/doctors", json={
        "givenName": "Nimal", "familyName": "Perera", "contact": "+94 77 555 0100",
        "email": email, "slmcRegistrationNumber": "SLMC-E2E", "qualifications": "MBBS",
        "practitionerAddress": "1 Test Road, Colombo 03", "instituteName": "E2E Clinic",
        "rubberStampImage": "data:image/png;base64," + base64.b64encode(png()).decode(),
    })
    assert r.status_code == 201, r.text
    body = r.json()
    owner = Browser()
    try:
        owner.redeem_setup_code(body["setup"]["link"], body["setup"]["code"], secret)
    finally:
        owner.close()
    return Person(email, secret, body["username"], "doctor")


def png(width: int = 48, height: int = 24) -> bytes:
    """A real PNG (a dark box on white): enough for a rubber stamp, and one
    the browser can decode for the stamp editor."""
    rows = b"".join(
        b"\x00" + b"".join(
            b"\x20\x20\x60" if 4 <= x < width - 4 and 4 <= y < height - 4 else b"\xff\xff\xff"
            for x in range(width)
        )
        for y in range(height)
    )

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
