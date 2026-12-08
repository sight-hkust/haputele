"""Unit tests for the shared credential validators.

Anchors the contract so every credential-setting path can't silently
drift on what counts as a 'weak', 'too-short', 'too-long', or
whitespace-bearing password, or on what makes a login email invalid.
"""
import pytest

from app.errors import HTTPException
from app.services.credentials import (
    MAX_EMAIL_LEN,
    MAX_PASSWORD_LEN,
    MIN_PASSWORD_LEN,
    is_placeholder_email,
    validate_new_email,
    validate_new_password,
)


def _detail(exc: HTTPException) -> dict:
    assert isinstance(exc.detail, dict), exc.detail
    return exc.detail


def test_min_password_length_is_ten():
    # If this changes, the wizard's UI hint needs to change too.
    assert MIN_PASSWORD_LEN == 10


def test_max_password_length_is_seventy_two_bytes():
    # bcrypt 5.0's hard input limit. If this changes, the frontend mirror
    # in frontend/src/lib/credentials.ts needs to change with it — the
    # parity test will say so, not this assertion.
    assert MAX_PASSWORD_LEN == 72


def test_validate_accepts_strong_password():
    validate_new_password("correct-horse-battery-staple")


def test_validate_rejects_short_password():
    with pytest.raises(HTTPException) as exc:
        validate_new_password("short")
    assert _detail(exc.value)["error"] == "setup_password_too_short"
    assert _detail(exc.value)["min"] == MIN_PASSWORD_LEN


def test_validate_min_password_length_boundary():
    """Exactly `MIN_PASSWORD_LEN` chars must be accepted; one fewer rejected."""
    # One below the threshold raises.
    with pytest.raises(HTTPException):
        validate_new_password("a" * (MIN_PASSWORD_LEN - 1))
    # Exactly at the threshold passes.
    validate_new_password("a" * MIN_PASSWORD_LEN)


# ── password: bcrypt 5.0 byte cap ─────────────────────────────────────
#
# bcrypt 5.0 raises ValueError past 72 UTF-8 bytes (4.x silently
# truncated), so the gate exists to keep the write paths answering 422
# instead of the hasher 500ing. The unit is bytes of the UTF-8 encoding,
# not characters — the mirror of that rule on the client is TextEncoder,
# not `.length`.


def test_validate_rejects_overlong_password():
    with pytest.raises(HTTPException) as exc:
        validate_new_password("p" * (MAX_PASSWORD_LEN + 1))
    assert _detail(exc.value)["error"] == "password_too_long"
    assert _detail(exc.value)["max"] == MAX_PASSWORD_LEN


def test_validate_max_password_length_boundary():
    """Exactly `MAX_PASSWORD_LEN` bytes must be accepted; one more rejected."""
    # Exactly at the threshold passes.
    validate_new_password("a" * MAX_PASSWORD_LEN)
    # One byte over raises.
    with pytest.raises(HTTPException) as exc:
        validate_new_password("a" * (MAX_PASSWORD_LEN + 1))
    assert _detail(exc.value)["error"] == "password_too_long"


def test_validate_counts_bytes_not_characters():
    """30 CJK characters is only 30 to `.length` but 90 bytes to bcrypt —
    well under any character-based limit, comfortably over bcrypt's."""
    with pytest.raises(HTTPException) as exc:
        validate_new_password("密" * 30)
    assert _detail(exc.value)["error"] == "password_too_long"
    # ...while the same byte budget in ASCII is fine.
    validate_new_password("a" * 72)


def test_validate_byte_cap_runs_after_the_other_rules():
    """Order pinned by the validator's docstring: a password that also has
    edge whitespace reports that, not the byte cap."""
    with pytest.raises(HTTPException) as exc:
        validate_new_password(" " + "密" * 30)
    assert _detail(exc.value)["error"] == "password_whitespace"


def test_validate_rejects_weak_password_case_insensitive():
    # "Administrator" is 13 chars (>= MIN_PASSWORD_LEN) so the length
    # check passes; lowercased it hits the weak-password set, which is
    # what we're verifying.
    with pytest.raises(HTTPException) as exc:
        validate_new_password("Administrator")
    assert _detail(exc.value)["error"] == "setup_password_weak"


# ── password: whitespace policy ───────────────────────────────────────
#
# Edge whitespace is rejected; internal whitespace is explicitly allowed
# so passphrases stay usable.


@pytest.mark.parametrize("pw", [" leadingspace1", "trailingspace1 ", " both1234567 ", "\ttab1234567"])
def test_validate_rejects_edge_whitespace_password(pw):
    with pytest.raises(HTTPException) as exc:
        validate_new_password(pw)
    assert _detail(exc.value)["error"] == "password_whitespace"


def test_validate_accepts_internal_whitespace_password():
    """Passphrases are the strongest thing a human picks unaided."""
    assert validate_new_password("correct horse battery") == "correct horse battery"


def test_whitespace_cannot_pad_a_short_password_past_the_length_gate():
    """"1234 5678 " is ten characters and only eight are real.

    Edge-whitespace must be checked BEFORE length or padding defeats the
    minimum entirely.
    """
    with pytest.raises(HTTPException) as exc:
        validate_new_password("1234 5678 ")
    assert _detail(exc.value)["error"] == "password_whitespace"


def test_validate_returns_password_unchanged():
    """Never normalise — what the user typed is what gets hashed."""
    assert validate_new_password("correct-horse-battery") == "correct-horse-battery"


# ── login email (plan §3.2) ───────────────────────────────────────────


def test_email_is_trimmed_and_lowercased():
    """Kratos stores and compares the login email lowercased."""
    assert validate_new_email("  Nimal.Perera@Clinic.Example ") == "nimal.perera@clinic.example"


@pytest.mark.parametrize("value", ["", "   "])
def test_email_is_required(value):
    with pytest.raises(HTTPException) as exc:
        validate_new_email(value)
    assert _detail(exc.value)["error"] == "email_required"


@pytest.mark.parametrize("value", ["nimal", "nimal@", "@clinic.example", "ni mal@clinic.example", "nimal@clinic"])
def test_email_rejects_malformed_addresses(value):
    with pytest.raises(HTTPException) as exc:
        validate_new_email(value)
    assert _detail(exc.value)["error"] == "email_invalid"


def test_email_rejects_overlong_addresses():
    with pytest.raises(HTTPException) as exc:
        validate_new_email("a" * MAX_EMAIL_LEN + "@clinic.example")
    assert _detail(exc.value)["error"] == "email_too_long"


def test_placeholder_domain_is_accepted():
    """Staff with no mailbox (D24). email-validator rejects every `.local`
    domain, so the placeholder gets a targeted rule."""
    assert validate_new_email("Nimal.HW@Haputele.Local") == "nimal.hw@haputele.local"
    assert is_placeholder_email("nimal.hw@haputele.local")


@pytest.mark.parametrize("value", ["x@printer.local", "x@haputele.local.example.local", "x@sub.haputele.local"])
def test_other_local_domains_are_still_rejected(value):
    with pytest.raises(HTTPException) as exc:
        validate_new_email(value)
    assert _detail(exc.value)["error"] == "email_invalid"


def test_placeholder_local_part_gets_the_normal_syntax_rules():
    with pytest.raises(HTTPException) as exc:
        validate_new_email("ni mal@haputele.local")
    assert _detail(exc.value)["error"] == "email_invalid"
