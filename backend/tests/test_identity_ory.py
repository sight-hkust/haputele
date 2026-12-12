"""OryIdentityProvider: the calls it makes, and how it reports failures.

Runs over `httpx.MockTransport`, so no Kratos or Hydra is needed. The
request shapes are the ones verified against Kratos v26.2.0 in Phase 0
(ory/spikes/recovery/run.py); these tests pin them so a refactor can't
drift away from them. No database: this module needs none.
"""
import json
import uuid
from datetime import timedelta

import httpx
import pytest

from app.services.identity import (
    IdentityConflict,
    IdentityUnavailable,
    OryIdentityProvider,
)


KRATOS = "http://kratos:4434"
HYDRA = "http://hydra:4445"
PUBLIC = "http://kratos:4433"
ID = uuid.UUID("7d0b6a3e-2d6c-4f9a-9a57-1c3f5f0f9b11")


class Recorder:
    """A MockTransport handler that answers from a queue and records
    every request."""

    def __init__(self, *responses: httpx.Response | Exception):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def body(self, i: int = 0):
        return json.loads(self.requests[i].content)


def provider(recorder: Recorder) -> OryIdentityProvider:
    return OryIdentityProvider(KRATOS, HYDRA, transport=httpx.MockTransport(recorder))


def test_create_posts_a_passwordless_staff_identity():
    rec = Recorder(httpx.Response(201, json={"id": str(ID), "traits": {"email": "a@b.lk"}}))
    assert provider(rec).create("a@b.lk") == ID
    req = rec.requests[0]
    assert (req.method, str(req.url)) == ("POST", f"{KRATOS}/admin/identities")
    assert req.headers["accept"] == "application/json"
    # No credentials at all: the person chooses a password with a setup code (D28).
    assert rec.body() == {"schema_id": "staff", "traits": {"email": "a@b.lk"}, "state": "active"}


def test_create_reports_a_taken_email_as_a_conflict():
    rec = Recorder(httpx.Response(409, json={"error": {"code": 409}}))
    with pytest.raises(IdentityConflict):
        provider(rec).create("a@b.lk")


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("refused"),
    httpx.ReadTimeout("slow"),
    httpx.Response(500, text="boom"),
    httpx.Response(400, json={"error": {"reason": "schema"}}),
    httpx.Response(201, text="not json"),
    httpx.Response(201, json={"no": "id"}),
])
def test_create_reports_anything_else_as_unavailable(failure):
    with pytest.raises(IdentityUnavailable):
        provider(Recorder(failure)).create("a@b.lk")


def test_set_email_patches_the_trait_and_reports_a_conflict():
    rec = Recorder(httpx.Response(200, json={}), httpx.Response(409, json={}))
    idp = provider(rec)
    idp.set_email(ID, "new@b.lk")
    req = rec.requests[0]
    assert (req.method, str(req.url)) == ("PATCH", f"{KRATOS}/admin/identities/{ID}")
    assert rec.body() == [{"op": "replace", "path": "/traits/email", "value": "new@b.lk"}]
    with pytest.raises(IdentityConflict):
        idp.set_email(ID, "taken@b.lk")


@pytest.mark.parametrize("active,state", [(True, "active"), (False, "inactive")])
def test_set_active_patches_the_state(active, state):
    rec = Recorder(httpx.Response(200, json={}))
    provider(rec).set_active(ID, active)
    assert rec.body() == [{"op": "replace", "path": "/state", "value": state}]


def test_set_active_on_a_missing_identity_is_unavailable():
    # Not silently fine: enabling an account whose identity is gone must
    # surface, or the person would stay locked out with no trace.
    with pytest.raises(IdentityUnavailable):
        provider(Recorder(httpx.Response(404, json={}))).set_active(ID, True)


@pytest.mark.parametrize("status", [204, 404])
def test_delete_treats_already_gone_as_done(status):
    rec = Recorder(httpx.Response(status))
    provider(rec).delete(ID)
    assert (rec.requests[0].method, str(rec.requests[0].url)) == (
        "DELETE", f"{KRATOS}/admin/identities/{ID}",
    )


def test_revoke_sessions_ends_kratos_then_hydra_sessions():
    rec = Recorder(httpx.Response(204), httpx.Response(204))
    provider(rec).revoke_sessions(ID)
    kratos, hydra = rec.requests
    assert (kratos.method, str(kratos.url)) == (
        "DELETE", f"{KRATOS}/admin/identities/{ID}/sessions",
    )
    assert hydra.method == "DELETE"
    assert hydra.url.copy_with(query=None) == httpx.URL(f"{HYDRA}/admin/oauth2/auth/sessions/login")
    assert hydra.url.params["subject"] == str(ID)


def test_revoke_sessions_fails_when_hydra_does():
    rec = Recorder(httpx.Response(204), httpx.ConnectError("hydra down"))
    with pytest.raises(IdentityUnavailable):
        provider(rec).revoke_sessions(ID)


def test_issue_setup_code_returns_the_code_and_its_flow():
    rec = Recorder(httpx.Response(201, json={
        "recovery_link": "http://localhost:4433/self-service/recovery?flow=f-123&token=x",
        "recovery_code": "482913",
        "expires_at": "2026-12-10T08:00:00.123456Z",
    }))
    code = provider(rec).issue_setup_code(ID, timedelta(hours=24))
    assert rec.body() == {"identity_id": str(ID), "expires_in": "86400s"}
    assert str(rec.requests[0].url) == f"{KRATOS}/admin/recovery/code"
    assert code.code == "482913"
    assert code.flow_id == "f-123"
    # The frontend's page, not Kratos's: the code only works in its flow.
    assert code.path == "/recovery?flow=f-123"
    assert code.expires_at.tzinfo is not None


def test_issue_setup_code_without_a_flow_is_unavailable():
    rec = Recorder(httpx.Response(201, json={
        "recovery_link": "http://localhost:4433/self-service/recovery",
        "recovery_code": "1", "expires_at": "2026-12-10T08:00:00Z",
    }))
    with pytest.raises(IdentityUnavailable):
        provider(rec).issue_setup_code(ID, timedelta(hours=24))


def test_create_can_start_inactive():
    rec = Recorder(httpx.Response(201, json={"id": str(ID)}))
    provider(rec).create("a@b.lk", active=False)
    assert rec.body()["state"] == "inactive"


def public_provider(recorder: Recorder) -> OryIdentityProvider:
    return OryIdentityProvider(
        KRATOS, HYDRA, kratos_public_url=PUBLIC, transport=httpx.MockTransport(recorder),
    )


def test_ending_a_browser_session_finds_it_by_cookie_then_deletes_only_it():
    rec = Recorder(
        httpx.Response(200, json={"id": "sess-1", "identity": {"id": str(ID)}}),
        httpx.Response(204),
    )
    assert public_provider(rec).end_browser_session("MTc2abc") is True
    whoami, delete = rec.requests
    assert (whoami.method, str(whoami.url)) == ("GET", f"{PUBLIC}/sessions/whoami")
    assert whoami.headers["cookie"] == "ory_kratos_session=MTc2abc"
    # The one session, through the admin API; not all of the identity's.
    assert (delete.method, str(delete.url)) == ("DELETE", f"{KRATOS}/admin/sessions/sess-1")


@pytest.mark.parametrize("status", [401, 403])
def test_a_cookie_naming_no_live_session_ends_nothing(status):
    rec = Recorder(httpx.Response(status, json={"error": {"id": "session_inactive"}}))
    assert public_provider(rec).end_browser_session("stale") is False
    assert len(rec.requests) == 1


def test_a_session_already_gone_counts_as_ended():
    rec = Recorder(httpx.Response(200, json={"id": "sess-1"}), httpx.Response(404))
    assert public_provider(rec).end_browser_session("c") is True


@pytest.mark.parametrize("cookie", ["", "a;b", "a\r\nX-Evil: 1", "café"])
def test_a_malformed_cookie_is_never_forwarded(cookie):
    rec = Recorder()
    assert public_provider(rec).end_browser_session(cookie) is False
    assert rec.requests == []


def test_ending_a_browser_session_needs_the_public_url():
    with pytest.raises(IdentityUnavailable):
        provider(Recorder()).end_browser_session("c")


def test_kratos_down_while_ending_a_browser_session_is_unavailable():
    rec = Recorder(httpx.ConnectError("down"))
    with pytest.raises(IdentityUnavailable):
        public_provider(rec).end_browser_session("c")


# ── whose session a browser holds (#263) ─────────────────────────────


def test_the_identity_of_a_browser_session_is_whoamis():
    rec = Recorder(httpx.Response(200, json={"id": "sess-1", "identity": {"id": str(ID)}}))
    assert public_provider(rec).session_identity("MTc2abc") == ID
    (whoami,) = rec.requests
    assert (whoami.method, str(whoami.url)) == ("GET", f"{PUBLIC}/sessions/whoami")
    assert whoami.headers["cookie"] == "ory_kratos_session=MTc2abc"


@pytest.mark.parametrize("status", [401, 403])
def test_a_cookie_naming_no_live_session_has_no_identity(status):
    rec = Recorder(httpx.Response(status, json={"error": {"id": "session_inactive"}}))
    assert public_provider(rec).session_identity("stale") is None


@pytest.mark.parametrize("cookie", ["", "a;b", "a\r\nX-Evil: 1", "café"])
def test_a_malformed_cookie_is_never_asked_about(cookie):
    rec = Recorder()
    assert public_provider(rec).session_identity(cookie) is None
    assert rec.requests == []


@pytest.mark.parametrize("body", [
    {"id": "sess-1"},
    {"id": "sess-1", "identity": None},
    {"id": "sess-1", "identity": {"id": "not-a-uuid"}},
    {"id": "sess-1", "identity": {}},
], ids=["no-identity", "null-identity", "bad-id", "no-id"])
def test_whoami_without_an_identity_id_is_unavailable(body):
    rec = Recorder(httpx.Response(200, json=body))
    with pytest.raises(IdentityUnavailable):
        public_provider(rec).session_identity("c")


@pytest.mark.parametrize("answer", [httpx.ConnectError("down"), httpx.Response(500)])
def test_kratos_down_while_asking_whose_session_is_unavailable(answer):
    with pytest.raises(IdentityUnavailable):
        public_provider(Recorder(answer)).session_identity("c")
