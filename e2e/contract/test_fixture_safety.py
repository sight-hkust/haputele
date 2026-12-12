"""Local checks for the destructive steps in the rerun fixtures."""
import pytest

from stack import address, is_suite_sysadmin


def test_generated_sysadmin_can_be_reset():
    assert is_suite_sysadmin(address("sysadmin"))


@pytest.mark.parametrize("email", [
    "manual@e2e.example", "sysadmin@e2e.example", "sysadmin+abcdef-1@other.example",
    "sysadmin+abcdef-1@e2e.example.org", "sysadmin+abcdef-1@e2eXexample", "",
])
def test_other_accounts_cannot_be_reset(email):
    assert not is_suite_sysadmin(email)
