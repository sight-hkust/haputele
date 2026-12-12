"""OryIdentityProvider's reads (#222): `get` and `list_all`.

The webhook reads an identity back rather than trusting the payload, and
the reconcile job lists every identity with its password's `updated_at`.
The shapes were confirmed against Kratos v26.2.0 [verified-live, #222]:
the list carries credentials only when `include_credential` names a type,
and pages through the `Link` header (keyset pagination). Naming `password`
would also return every password hash, so it names `code` (#276). No
database.
"""
import uuid
from datetime import datetime, timezone

import httpx
import pytest

from app.services.identity import IdentityUnavailable, OryIdentityProvider


KRATOS = "http://kratos:4434"
HYDRA = "http://hydra:4445"
ID = uuid.UUID("7d0b6a3e-2d6c-4f9a-9a57-1c3f5f0f9b11")


def _identity(identity_id=ID, *, email="a@clinic.example", state="active", password_at=None):
    body = {
        "id": str(identity_id),
        "schema_id": "staff",
        "state": state,
        "traits": {"email": email},
        "created_at": "2026-12-01T08:00:00.123456Z",
    }
    if password_at is not None:
        body["credentials"] = {"password": {
            "type": "password", "identifiers": [email], "version": 0,
            "created_at": "2026-12-01T08:00:00.123456Z", "updated_at": password_at,
        }}
    return body


class Recorder:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def provider(rec):
    return OryIdentityProvider(KRATOS, HYDRA, transport=httpx.MockTransport(rec))


# ── get ──────────────────────────────────────────────────────────────


def test_get_reads_the_identity_and_its_password_timestamp():
    rec = Recorder(httpx.Response(200, json=_identity(
        email="nimal@clinic.example", state="inactive", password_at="2026-12-02T09:30:00.5Z",
    )))
    record = provider(rec).get(ID)
    assert record is not None
    assert str(rec.requests[0].url) == f"{KRATOS}/admin/identities/{ID}"
    assert record.id == ID
    assert record.email == "nimal@clinic.example"
    assert record.active is False
    assert record.created_at == datetime(2026, 12, 1, 8, 0, 0, 123456, tzinfo=timezone.utc)
    assert record.password_updated_at == datetime(2026, 12, 2, 9, 30, 0, 500000, tzinfo=timezone.utc)


def test_get_of_a_missing_identity_is_none():
    rec = Recorder(httpx.Response(404, json={"error": {"code": 404}}))
    assert provider(rec).get(ID) is None


@pytest.mark.parametrize("response", [
    httpx.Response(500, json={"error": {}}),
    httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"no": "id"}),
    httpx.ConnectError("refused"),
])
def test_get_reports_kratos_trouble_as_unavailable(response):
    with pytest.raises(IdentityUnavailable):
        provider(Recorder(response)).get(ID)


# ── list_all ─────────────────────────────────────────────────────────


def test_list_all_asks_for_credentials_but_never_password_hashes():
    rec = Recorder(httpx.Response(200, json=[_identity(password_at="2026-12-02T09:30:00Z")]))
    [record] = list(provider(rec).list_all())
    url = rec.requests[0].url
    assert url.path == "/admin/identities"
    # `password` would bring every hashed_password with it (#276).
    assert url.params.get_list("include_credential") == ["code"]
    assert int(url.params["page_size"]) > 0
    assert record.password_updated_at == datetime(2026, 12, 2, 9, 30, tzinfo=timezone.utc)


def test_list_all_follows_the_link_header_to_the_last_page():
    a, b, c = (uuid.uuid4() for _ in range(3))
    next_page = f"{KRATOS}/admin/identities?include_credential=code&page_size=2&page_token=abc"
    rec = Recorder(
        httpx.Response(
            200, json=[_identity(a), _identity(b)],
            headers={"Link": f'<{KRATOS}/admin/identities?page_size=2>; rel="first",'
                             f'<{next_page}>; rel="next"'},
        ),
        httpx.Response(
            200, json=[_identity(c)],
            headers={"Link": f'<{KRATOS}/admin/identities?page_size=2>; rel="first"'},
        ),
    )
    assert [r.id for r in provider(rec).list_all()] == [a, b, c]
    assert str(rec.requests[1].url) == next_page


def test_list_all_stops_on_an_empty_page_or_a_repeated_link():
    looping = f"{KRATOS}/admin/identities?page_token=same"
    rec = Recorder(
        httpx.Response(200, json=[_identity()], headers={"Link": f'<{looping}>; rel="next"'}),
        httpx.Response(200, json=[_identity(uuid.uuid4())], headers={"Link": f'<{looping}>; rel="next"'}),
    )
    assert len(list(provider(rec).list_all())) == 2
    assert len(rec.requests) == 2

    rec = Recorder(httpx.Response(200, json=[], headers={"Link": f'<{looping}>; rel="next"'}))
    assert list(provider(rec).list_all()) == []
    assert len(rec.requests) == 1


def test_a_credential_never_written_has_no_password_change():
    # Every identity has a password credential; created_at equals
    # updated_at until it's first written [verified-live].
    rec = Recorder(httpx.Response(200, json=[
        _identity(password_at="2026-12-01T08:00:00.123456Z"),
        _identity(uuid.uuid4(), password_at="2026-12-03T10:00:00Z"),
    ]))
    fresh, chosen = provider(rec).list_all()
    assert fresh.password_created_at == fresh.password_updated_at
    assert fresh.password_changed_at is None
    assert chosen.password_changed_at == datetime(2026, 12, 3, 10, tzinfo=timezone.utc)


def test_an_identity_without_a_password_credential_has_no_timestamp():
    rec = Recorder(httpx.Response(200, json=[_identity()]))
    [record] = list(provider(rec).list_all())
    assert record.password_updated_at is None


@pytest.mark.parametrize("response", [
    httpx.Response(503, json={}),
    httpx.Response(200, json={"not": "a list"}),
    httpx.Response(200, json=[{"traits": {}}]),
])
def test_list_all_reports_kratos_trouble_as_unavailable(response):
    with pytest.raises(IdentityUnavailable):
        list(provider(Recorder(response)).list_all())


# ── find_by_email ────────────────────────────────────────────────────


def test_find_by_email_never_asks_for_password_hashes():
    rec = Recorder(httpx.Response(200, json=[_identity(password_at="2026-12-02T09:30:00Z")]))
    record = provider(rec).find_by_email("nimal@example.org")
    url = rec.requests[0].url
    assert url.params["credentials_identifier"] == "nimal@example.org"
    # `password` would bring the hashed_password with it (#276).
    assert url.params.get_list("include_credential") == ["code"]
    assert record is not None
    assert record.password_updated_at == datetime(2026, 12, 2, 9, 30, tzinfo=timezone.utc)
