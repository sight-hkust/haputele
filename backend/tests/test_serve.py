"""app.serve: the public API and the internal listener in one process (#222).

The internal listener (Kratos's webhook and courier) is a separate app on
its own port, so Caddy, which only proxies api:8000, can never reach it.

The process must also exit when either listener fails, so that compose's
`restart: unless-stopped` brings it back: the other listener is stopped
cleanly, and the exit status is 3, uvicorn's own for a failed start.
"""
import asyncio
import contextlib
import os
import signal
import socket

import pytest

import app.internal
import app.main
from app import serve
from app.config import settings


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_two_listeners_on_their_own_ports(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_HOST", "127.0.0.1")
    monkeypatch.setattr(settings, "INTERNAL_PORT", 8001)
    public, internal = serve.servers("0.0.0.0", 8000)
    assert (public.config.app, public.config.host, public.config.port) == ("app.main:app", "0.0.0.0", 8000)
    assert (internal.config.app, internal.config.host, internal.config.port) == (
        "app.internal:app", "127.0.0.1", 8001)
    assert not public.config.server_header and not internal.config.server_header


def test_both_serve_and_stop_together(monkeypatch, initialized_system):
    import httpx

    public_port, internal_port = _free_port(), _free_port()
    monkeypatch.setattr(settings, "INTERNAL_HOST", "127.0.0.1")
    monkeypatch.setattr(settings, "INTERNAL_PORT", internal_port)
    servers = serve.servers("127.0.0.1", public_port)

    async def scenario():
        task = asyncio.create_task(serve._serve(servers))
        while not all(s.started for s in servers):
            await asyncio.sleep(0.05)
        async with httpx.AsyncClient() as http:
            public = await http.post(f"http://127.0.0.1:{public_port}/internal/kratos/events", json={})
            internal = await http.get(f"http://127.0.0.1:{internal_port}/health")
            hidden = await http.get(f"http://127.0.0.1:{internal_port}/openapi.json")
        # What `docker compose stop` sends; a clean stop returns, exit 0.
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(task, 10)
        return public.status_code, internal.status_code, hidden.status_code

    assert asyncio.run(scenario()) == (404, 200, 404)


def _listeners(monkeypatch, failing: str, events: list[str]) -> list:
    """The real two servers, with one app's start failing and the other's
    lifespan only noting that it came up and went down."""
    apps = {"public": app.main.app, "internal": app.internal.app}

    @contextlib.asynccontextmanager
    async def fails(_app):
        raise RuntimeError("the database isn't up yet")
        yield

    def noting(name):
        @contextlib.asynccontextmanager
        async def lifespan(_app):
            events.append(f"{name} up")
            yield
            events.append(f"{name} down")
        return lifespan

    for name, asgi in apps.items():
        monkeypatch.setattr(asgi.router, "lifespan_context", fails if name == failing else noting(name))
    monkeypatch.setattr(settings, "INTERNAL_HOST", "127.0.0.1")
    monkeypatch.setattr(settings, "INTERNAL_PORT", _free_port())
    return serve.servers("127.0.0.1", _free_port())


@pytest.mark.parametrize("failing, other", [("public", "internal"), ("internal", "public")])
def test_a_failed_start_stops_the_other_listener_and_exits_3(monkeypatch, failing, other):
    events: list[str] = []
    servers = _listeners(monkeypatch, failing, events)

    with pytest.raises(SystemExit) as exited:
        asyncio.run(asyncio.wait_for(serve._serve(servers), 10))

    assert exited.value.code == 3
    # Stopped, not cancelled: its own shutdown ran.
    assert f"{other} down" in events


class _ReturnsAtOnce(serve._Server):
    """What an older uvicorn did on a failed start: return, never started."""

    async def serve(self, sockets=None) -> None:
        return None


def test_a_listener_that_returns_unasked_stops_the_other_and_exits_3(monkeypatch):
    events: list[str] = []
    public, internal = _listeners(monkeypatch, "none", events)
    quitter = _ReturnsAtOnce(public.config)

    with pytest.raises(SystemExit) as exited:
        asyncio.run(asyncio.wait_for(serve._serve([quitter, internal]), 10))

    assert exited.value.code == 3
    assert "internal down" in events


def test_a_listener_that_stops_unasked_after_starting_exits_3(monkeypatch):
    events: list[str] = []
    servers = _listeners(monkeypatch, "none", events)

    async def scenario():
        task = asyncio.create_task(serve._serve(servers))
        while not all(s.started for s in servers):
            await asyncio.sleep(0.05)
        servers[1].should_exit = True  # no signal: something else ended it
        await asyncio.wait_for(task, 10)

    with pytest.raises(SystemExit) as exited:
        asyncio.run(scenario())

    assert exited.value.code == 3
    assert "public down" in events
