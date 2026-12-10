"""OryIdentityProvider.configured_oidc_providers (#261).

Kratos's OIDC providers are static config, and a login flow lists each as
an `oidc` node, `attributes.name == "provider"`, `attributes.value == <id>`
[verified-live, SSO-1a]. The app creates an API login flow on Kratos's
public API and reads them. No database.
"""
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
