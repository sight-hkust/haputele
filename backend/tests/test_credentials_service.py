"""Unit tests for the login-email validator.

Anchors the contract so every path that sets a login email agrees on what
makes one invalid. There are no password rules: Kratos holds passwords and
applies its own policy (D28).
"""
import pytest

from app.errors import HTTPException
from app.services.credentials import (
    MAX_EMAIL_LEN,
    is_placeholder_email,
    validate_new_email,
)


def _detail(exc: HTTPException) -> dict:
    assert isinstance(exc.detail, dict), exc.detail
    return exc.detail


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
