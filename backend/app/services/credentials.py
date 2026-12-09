"""The login-email rule for every flow that sets one.

  email — the login identifier (plan §3.2). Trimmed and lowercased, at most
          MAX_EMAIL_LEN characters, and valid per email-validator, except
          that addresses at exactly PLACEHOLDER_EMAIL_DOMAIN are accepted
          for staff with no mailbox (D24). Usernames are no longer chosen:
          services/accounts.py derives them (D23).

There are no password rules: the app never takes a password (D28). Kratos
holds them and applies its own policy (plan §4).

The rule is exposed as an **annotated Pydantic type** (`NewEmail`) rather
than a function the caller must remember to invoke: a rule attached to the
field's type can't be forgotten by the next endpoint someone adds.

The validator raises the usual `unprocessable(...)` HTTPException. Pydantic
lets non-ValueError exceptions propagate, so FastAPI's registered
HTTPException handler renders the normal `{"detail": {"error": code}}`
envelope and the frontend's error-codes table resolves it like any other.
"""
from __future__ import annotations

from typing import Annotated

from email_validator import EmailNotValidError, validate_email
from pydantic import AfterValidator

from ..config import settings
from ..errors import unprocessable


# accounts.email and doctor.email are String(320). email-validator's own
# limits are tighter, so this only guards the column.
MAX_EMAIL_LEN = 320


def is_placeholder_email(address: str) -> bool:
    """Whether `address` is at the placeholder domain, which receives no mail."""
    domain = address.rpartition("@")[2]
    return domain.lower() == settings.PLACEHOLDER_EMAIL_DOMAIN.lower()


def validate_new_email(value: str) -> str:
    """Apply the login-email rules and return the stored form.

    Raises `email_required` / `email_too_long` / `email_invalid`. It
    normalises rather than rejects: surrounding whitespace is dropped and
    the address is lowercased, because Kratos stores the login identifier
    lowercased and compares it that way.

    email-validator refuses every `.local` domain as special-use, so a
    placeholder address's local part is checked against a stand-in domain
    instead: it gets exactly the syntax rules any other address gets, and
    no other `.local` address (`x@printer.local`) gets through.
    """
    address = value.strip().lower()
    if not address:
        raise unprocessable("email_required")
    if len(address) > MAX_EMAIL_LEN:
        raise unprocessable("email_too_long", max=MAX_EMAIL_LEN)
    local, at, _ = address.rpartition("@")
    placeholder = at and is_placeholder_email(address)
    probe = f"{local}@example.com" if placeholder else address
    try:
        normalized = validate_email(probe, check_deliverability=False).normalized
    except EmailNotValidError:
        raise unprocessable("email_invalid")
    if placeholder:
        return f"{normalized.rpartition('@')[0].lower()}@{settings.PLACEHOLDER_EMAIL_DOMAIN.lower()}"
    return normalized.lower()


# Annotate any request model that sets a login email with this.
NewEmail = Annotated[str, AfterValidator(validate_new_email)]
