"""Shared login-email + password rules for every account-setting flow.

Policy (see the `Credential policy` section of the PR that introduced this):

  email    — the login identifier (plan §3.2). Trimmed and lowercased, at
             most MAX_EMAIL_LEN characters, and valid per email-validator,
             except that addresses at exactly PLACEHOLDER_EMAIL_DOMAIN are
             accepted for staff with no mailbox (D24). Usernames are no
             longer chosen: services/accounts.py derives them (D23).
  password — no leading/trailing whitespace; internal whitespace is fine,
             so passphrases like "correct horse battery staple" stay usable.
  password — at most MAX_PASSWORD_LEN UTF-8 bytes. bcrypt 5.0 raises on
             longer input where 4.x silently truncated, so the cap lives
             here, on the write paths — otherwise every credential write
             with an oversized password would 500. Counted in bytes of the
             UTF-8 encoding, not characters (a 25-character CJK passphrase
             is 75 bytes).
  password — at least MIN_PASSWORD_LEN characters.

Both rules are exposed as **annotated Pydantic types** (`NewEmail`,
`NewPassword`) rather than functions the caller must remember to invoke.
That is deliberate: the previous design was a plain `validate_new_password()`
call, and it reached only 3 of the 7 write paths — the four doctor paths
(`routers/doctors.py`, `services/doctor_invites.py`) silently never called
it. A rule attached to the field's type cannot be forgotten by the next
endpoint someone adds.

The validators raise the usual `unprocessable(...)` HTTPException. Pydantic
lets non-ValueError exceptions propagate, so FastAPI's registered
HTTPException handler renders the normal `{"detail": {"error": code}}`
envelope and the frontend's error-codes table resolves it like any other.

`LoginIn` must NOT use these types. Login *verifies* a credential; it never
*sets* policy. Applying these rules there would reject accounts whose
passwords predate the rule — locking out the very users the policy exists
to protect. See routers/auth.py.
"""
from __future__ import annotations

from typing import Annotated

from email_validator import EmailNotValidError, validate_email
from pydantic import AfterValidator

from ..config import settings
from ..errors import unprocessable


MIN_PASSWORD_LEN = 10
# accounts.email and doctor.email are String(320). email-validator's own
# limits are tighter, so this only guards the column.
MAX_EMAIL_LEN = 320

# bcrypt 5.0 hard-caps its input at 72 UTF-8 bytes — hashpw raises ValueError
# past that where 4.x silently truncated. Enforced here so the write paths
# answer 422 instead of the hasher 500ing. Bytes of the UTF-8 encoding, not
# characters. security.py's 4.x-compat fallback keeps its own constant rather
# than importing this one: it must stay 72 even if this policy ever loosens,
# because what it reproduces is what 4.x stored, not what we allow today.
MAX_PASSWORD_LEN = 72

# Obvious-weak strings rejected outright. Lower-cased exact match.
_WEAK_PASSWORDS = frozenset({
    "admin",
    "administrator",
    "healthworker",
    "sysadmin",
    "sys-admin",
    "password",
    "password1",
    "passw0rd",
    "letmein",
    "changeme",
    "dev-secret-change-me",
    "change-me-to-a-long-random-string",
})


def is_placeholder_email(address: str) -> bool:
    """Whether `address` is at the placeholder domain, which receives no mail."""
    domain = address.rpartition("@")[2]
    return domain.lower() == settings.PLACEHOLDER_EMAIL_DOMAIN.lower()


def validate_new_email(value: str) -> str:
    """Apply the login-email rules and return the stored form.

    Raises `email_required` / `email_too_long` / `email_invalid`. Unlike the
    password rule this normalises rather than rejects: surrounding
    whitespace is dropped and the address is lowercased, because Kratos
    stores the login identifier lowercased and compares it that way.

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


def validate_new_password(password: str) -> str:
    """Apply password rules; raise the first problem we find.

    Raises `password_whitespace` / `setup_password_weak` /
    `setup_password_too_short` / `password_too_long`. (The `setup_*` prefixes
    are historical — the wizard shipped first — and are kept so existing
    frontend copy keeps resolving.)

    Order matters. Edge-whitespace runs first because whitespace would
    otherwise pad a short secret past the length gate — "1234 5678 " is
    ten characters and four of them are real. Weak-check runs before
    length so a known-bad password like "password1" is reported as weak
    (you picked a known-bad base) rather than short — the security signal
    is more useful than the typing-more signal. The byte cap runs after
    the character minimum: anything over 72 UTF-8 bytes is necessarily at
    least ten characters, so the minimum can never mask it — and it counts
    encoded bytes, not characters, to match what bcrypt actually counts.

    Caller is responsible for username-taken checks (DB lookup).
    """
    if password != password.strip():
        raise unprocessable("password_whitespace")
    if password.lower() in _WEAK_PASSWORDS:
        raise unprocessable("setup_password_weak")
    if len(password) < MIN_PASSWORD_LEN:
        raise unprocessable("setup_password_too_short", min=MIN_PASSWORD_LEN)
    if len(password.encode("utf-8")) > MAX_PASSWORD_LEN:
        raise unprocessable("password_too_long", max=MAX_PASSWORD_LEN)
    return password


# Field types. Annotate any request model that *sets* a credential with
# these; never annotate a login payload with them.
NewEmail = Annotated[str, AfterValidator(validate_new_email)]
NewPassword = Annotated[str, AfterValidator(validate_new_password)]
