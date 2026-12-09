"""app.serve: the public API and the internal listener in one process (#222).

The internal listener (Kratos's webhook and courier) is a separate app on
its own port, so Caddy, which only proxies api:8000, can never reach it.
"""
import asyncio
import socket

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
        servers[0].should_exit = True
        servers[1].should_exit = True
        await asyncio.wait_for(task, 10)
        return public.status_code, internal.status_code, hidden.status_code

    assert asyncio.run(scenario()) == (404, 200, 404)
