"""ensure_oidc_client.py registers `haputele-web` idempotently (#221, plan
§2.6), against a fake Hydra admin API. No database needed."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.scripts import ensure_oidc_client as script


class FakeClients:
    """Hydra's /admin/clients and the token endpoint's client check."""

    def __init__(self) -> None:
        self.clients: dict[str, dict] = {}
        self.secrets: dict[str, str] = {}
        self.writes: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/oauth2/token":
            client_id, _, secret = base64.b64decode(
                request.headers["authorization"].removeprefix("Basic ")
            ).decode().partition(":")
            ok = self.secrets.get(client_id) == secret
            return httpx.Response(
                400 if ok else 401, json={"error": "invalid_grant" if ok else "invalid_client"}
            )
        if request.method == "POST" and path == "/admin/clients":
            body = json.loads(request.content)
            self.writes.append("POST")
            self.secrets[body["client_id"]] = body.pop("client_secret")
            self.clients[body["client_id"]] = body
            return httpx.Response(201, json=body)
        client_id = path.removeprefix("/admin/clients/")
        if request.method == "GET":
            if client_id not in self.clients:
                return httpx.Response(404, json={"error": "Unable to locate the resource"})
            return httpx.Response(200, json={**self.clients[client_id], "created_at": "x"})
        if request.method == "PUT":
            body = json.loads(request.content)
            self.writes.append("PUT")
            self.secrets[client_id] = body.pop("client_secret")
            self.clients[client_id] = body
            return httpx.Response(200, json=body)
        return httpx.Response(405)


@pytest.fixture
def hydra(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "OIDC_CLIENT_ID", "haputele-web")
    monkeypatch.setattr(settings, "OIDC_CLIENT_SECRET", "first-secret")
    monkeypatch.setattr(settings, "OIDC_REDIRECT_URI", "http://localhost:3000/api/auth/callback")
    monkeypatch.setattr(settings, "OIDC_EXTRA_REDIRECT_URIS", "http://localhost:8000/auth/callback")
    monkeypatch.setattr(settings, "OIDC_POST_LOGOUT_REDIRECT_URI", "http://localhost:3000/login")
    fake = FakeClients()
    transport = httpx.MockTransport(fake.handle)
    admin = httpx.Client(base_url="http://hydra-admin", transport=transport)
    public = httpx.Client(base_url="http://hydra", transport=transport)
    return fake, admin, public


def test_creates_then_leaves_alone(hydra):
    fake, admin, public = hydra
    assert script.ensure(admin, public) == "created"
    client = fake.clients["haputele-web"]
    assert client["redirect_uris"] == [
        "http://localhost:3000/api/auth/callback", "http://localhost:8000/auth/callback",
    ]
    assert client["scope"] == "openid"
    assert client["skip_consent"] is True and client["skip_logout_consent"] is True
    assert client["token_endpoint_auth_method"] == "client_secret_basic"

    assert script.ensure(admin, public) == "unchanged"
    assert fake.writes == ["POST"]


def test_updates_a_changed_setting(hydra, monkeypatch):
    from app.config import settings

    fake, admin, public = hydra
    script.ensure(admin, public)
    monkeypatch.setattr(settings, "OIDC_EXTRA_REDIRECT_URIS", "")

    assert script.ensure(admin, public) == "updated (redirect_uris)"
    assert fake.clients["haputele-web"]["redirect_uris"] == ["http://localhost:3000/api/auth/callback"]


def test_updates_a_rotated_secret(hydra, monkeypatch):
    from app.config import settings

    fake, admin, public = hydra
    script.ensure(admin, public)
    monkeypatch.setattr(settings, "OIDC_CLIENT_SECRET", "rotated-secret")

    assert script.ensure(admin, public) == "updated (client_secret)"
    assert fake.secrets["haputele-web"] == "rotated-secret"


def test_refuses_an_empty_secret(hydra, monkeypatch):
    from app.config import settings

    _, admin, public = hydra
    monkeypatch.setattr(settings, "OIDC_CLIENT_SECRET", "")
    with pytest.raises(RuntimeError):
        script.ensure(admin, public)


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(400, json=["invalid_grant"]),
        httpx.Response(400, json="invalid_grant"),
        httpx.Response(502, text="<html>Bad gateway</html>"),
    ],
    ids=["json-array", "json-string", "not-json"],
)
def test_a_token_endpoint_reply_that_is_not_an_error_object_means_rewrite(hydra, reply):
    """It says nothing about the secret: the script rewrites the client
    with the secret it has instead of crashing."""
    fake, admin, public = hydra
    assert script.ensure(admin, public) == "created"

    def handle(request: httpx.Request) -> httpx.Response:
        return reply if request.url.path == "/oauth2/token" else fake.handle(request)

    odd_public = httpx.Client(base_url="http://hydra", transport=httpx.MockTransport(handle))
    assert script.secret_works(odd_public) is False
    assert script.ensure(admin, odd_public) == "updated (client_secret)"
