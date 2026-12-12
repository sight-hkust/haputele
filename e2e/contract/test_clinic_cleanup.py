"""A shared development stack can contain institutions the suite does not own."""
from unittest.mock import Mock

import pytest

from institutions import _free_the_provider

DOMAIN = "clinic-a1b2c3-1.e2e.example"
CLINIC = {
    "name": "Clinic a1b2c3-1", "id": "our-id", "emailDomains": [DOMAIN],
    "kratosProviders": [{"id": "dev-clinic"}],
}
MEMBER = {
    "username": "worker", "email": f"someone+a1b2c3-2@{DOMAIN}",
    "institution": {"id": "our-id"},
}


def _ops(clinic, members):
    ops = Mock()
    ops.api.side_effect = [
        Mock(status_code=200, **{"json.return_value": rows})
        for rows in ([clinic], members)
    ] + [Mock(status_code=200), Mock(status_code=204)]
    return ops


@pytest.mark.parametrize("change", [
    {"name": "My clinic"},
    {"emailDomains": ["manual.e2e.example"]},
    {"emailDomains": [DOMAIN, "extra.e2e.example"]},
    {"kratosProviders": [{"id": "dev-clinic"}, {"id": "other"}]},
])
def test_no_cleanup_of_unrelated_clinic(change):
    ops = _ops({**CLINIC, **change}, [MEMBER])
    with pytest.raises(pytest.fail.Exception):
        _free_the_provider(ops)
    ops.api.assert_called_once_with("GET", "/institutions")


def test_check_every_member_before_moving_anyone():
    ops = _ops(CLINIC, [MEMBER, {**MEMBER, "email": f"manual@{DOMAIN}"}])
    with pytest.raises(pytest.fail.Exception):
        _free_the_provider(ops)
    assert [call.args[0] for call in ops.api.call_args_list] == ["GET", "GET"]


def test_cleanup_of_interrupted_run():
    ops = _ops(CLINIC, [MEMBER])
    _free_the_provider(ops)
    assert [call.args[0] for call in ops.api.call_args_list] == ["GET", "GET", "PATCH", "DELETE"]
