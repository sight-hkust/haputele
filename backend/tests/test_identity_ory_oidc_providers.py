"""OryIdentityProvider.configured_oidc_providers (#261), and oidc_links,
remove_oidc_link and end_login_session (#262).

Kratos's OIDC providers are static config, and a login flow lists each as
an `oidc` node, `attributes.name == "provider"`, `attributes.value == <id>`
[verified-live, SSO-1a]. The app creates an API login flow on Kratos's
public API and reads them.

An identity's links are its `oidc` credential's identifiers,
`<provider>:<subject>` [verified-live, SSO-1a], read from the admin API.
No database.
"""
import uuid

import httpx
import pytest

from app.services.identity import IdentityUnavailable, OryIdentityProvider


KRATOS = "http://kratos:4434"
KRATOS_PUBLIC = "http://kratos:4433"
HYDRA = "http://hydra:4445"


def _node(group, name, value, node_type="submit"):
    return {
        "type": "input", "group": group,
        "attributes": {"name": name, "type": node_type, "value": value, "node_type": "input"},
        "messages": [], "meta": {},
    }


def _flow(*nodes):
    return {"id": "a-flow", "type": "api", "ui": {"action": "x", "method": "POST", "nodes": list(nodes)}}


class Recorder:
    def __init__(self, response):
        self.response = response
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def provider(rec, *, public=KRATOS_PUBLIC):
    return OryIdentityProvider(
        KRATOS, HYDRA, kratos_public_url=public, transport=httpx.MockTransport(rec),
    )


def test_reads_the_provider_ids_from_a_login_flows_oidc_nodes():
    rec = Recorder(httpx.Response(200, json=_flow(
        _node("default", "csrf_token", "", node_type="hidden"),
        _node("default", "identifier", "", node_type="text"),
        _node("password", "method", "password"),
        _node("oidc", "provider", "clinic-a"),
        _node("oidc", "provider", "clinic-b"),
        # Not a provider button, and a node with no attributes.
        _node("oidc", "upstream_parameters.login_hint", "x"),
        {"type": "text", "group": "oidc"},
    )))
    assert provider(rec).configured_oidc_providers() == frozenset({"clinic-a", "clinic-b"})
    (request,) = rec.requests
    assert (request.method, str(request.url)) == ("GET", f"{KRATOS_PUBLIC}/self-service/login/api")


def test_with_the_oidc_method_off_there_are_none():
    rec = Recorder(httpx.Response(200, json=_flow(_node("password", "method", "password"))))
    assert provider(rec).configured_oidc_providers() == frozenset()


@pytest.mark.parametrize("response", [
    httpx.Response(500, json={"error": {}}),
    httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"id": "a-flow", "ui": {}}),
    httpx.ConnectError("refused"),
])
def test_a_kratos_that_doesnt_answer_properly_is_unavailable(response):
    with pytest.raises(IdentityUnavailable):
        provider(Recorder(response)).configured_oidc_providers()


def test_without_the_public_url_it_cant_ask():
    with pytest.raises(IdentityUnavailable):
        provider(Recorder(httpx.Response(200, json=_flow())), public=None).configured_oidc_providers()


# ── oidc_links (#262) ────────────────────────────────────────────────

IDENTITY = uuid.UUID("6f1c1f5e-2d1b-4c55-9f43-1d2b3c4d5e6f")


def _identity(**credentials):
    return {
        "id": str(IDENTITY), "schema_id": "staff", "state": "active",
        "traits": {"email": "someone@clinic.example"},
        "credentials": {
            "password": {"type": "password", "identifiers": ["someone@clinic.example"]},
            **credentials,
        },
    }


def test_reads_the_links_from_the_oidc_credentials_identifiers():
    rec = Recorder(httpx.Response(200, json=_identity(oidc={
        "type": "oidc", "identifiers": ["dev-clinic:sub-1", "other:sub:with:colons"],
    })))
    assert provider(rec).oidc_links(IDENTITY) == ["dev-clinic:sub-1", "other:sub:with:colons"]
    (request,) = rec.requests
    assert (request.method, str(request.url)) == ("GET", f"{KRATOS}/admin/identities/{IDENTITY}")
    # The identifiers come without asking; the config, with the upstream
    # tokens, isn't wanted.
    assert "include_credential" not in request.url.params


@pytest.mark.parametrize("response", [
    httpx.Response(200, json=_identity()),
    httpx.Response(200, json=_identity(oidc={"type": "oidc", "identifiers": []})),
    httpx.Response(200, json=_identity(oidc={"type": "oidc", "identifiers": None})),
    httpx.Response(404, json={"error": {"code": 404}}),
], ids=["no-oidc-credential", "unlinked", "null-identifiers", "no-identity"])
def test_no_links(response):
    assert provider(Recorder(response)).oidc_links(IDENTITY) == []


@pytest.mark.parametrize("response", [
    httpx.Response(500, json={"error": {}}),
    httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"id": str(IDENTITY)}),
    httpx.Response(200, json=_identity(oidc={"identifiers": "dev-clinic:sub-1"})),
    httpx.Response(200, json=_identity(oidc={"identifiers": [1]})),
    httpx.Response(200, json=_identity(oidc="dev-clinic:sub-1")),
    httpx.ConnectError("refused"),
], ids=["500", "not-json", "no-credentials", "identifiers-a-string", "not-strings",
        "oidc-a-string", "down"])
def test_a_kratos_that_doesnt_answer_properly_has_no_links_to_give(response):
    with pytest.raises(IdentityUnavailable):
        provider(Recorder(response)).oidc_links(IDENTITY)


# ── removing a link, ending one Hydra login session ──────────────────


def test_removes_one_link_by_its_identifier():
    rec = Recorder(httpx.Response(204))
    provider(rec).remove_oidc_link(IDENTITY, "dev-clinic:sub-1")
    (request,) = rec.requests
    assert request.method == "DELETE"
    assert str(request.url).split("?")[0] == f"{KRATOS}/admin/identities/{IDENTITY}/credentials/oidc"
    # Without an identifier Kratos refuses (400) [verified-live on v26.2.0].
    assert dict(request.url.params) == {"identifier": "dev-clinic:sub-1"}


def test_a_link_already_gone_is_removed():
    provider(Recorder(httpx.Response(404, json={"error": {"code": 404}}))).remove_oidc_link(
        IDENTITY, "dev-clinic:sub-1",
    )


@pytest.mark.parametrize("response", [
    httpx.Response(400, json={"error": {"code": 400}}),
    httpx.Response(500, json={"error": {}}),
    httpx.ConnectError("refused"),
], ids=["400", "500", "down"])
def test_a_link_kratos_wont_remove_is_unavailable(response):
    with pytest.raises(IdentityUnavailable):
        provider(Recorder(response)).remove_oidc_link(IDENTITY, "dev-clinic:sub-1")


def test_ends_the_one_hydra_login_session_a_sid_names():
    rec = Recorder(httpx.Response(204))
    provider(rec).end_login_session("a-sid")
    (request,) = rec.requests
    assert request.method == "DELETE"
    assert str(request.url).split("?")[0] == f"{HYDRA}/admin/oauth2/auth/sessions/login"
    # By `sid` alone: `subject` would end every login session of the identity.
    assert dict(request.url.params) == {"sid": "a-sid"}


def test_hydra_not_answering_is_unavailable():
    with pytest.raises(IdentityUnavailable):
        provider(Recorder(httpx.ConnectError("refused"))).end_login_session("a-sid")
