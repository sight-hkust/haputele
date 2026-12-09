"""Run the public API and the internal listener in one process.

    python -m app.serve [--host 0.0.0.0] [--port 8000]

- `app.main:app` on `--host`:`--port` (8000), proxied by Caddy at `/api/*`;
- `app.internal:app` on INTERNAL_HOST:INTERNAL_PORT (0.0.0.0:8001), for
  Kratos's webhook and courier only, never proxied (plan §2.7).

One process, two uvicorn servers on one event loop: the internal listener
costs no second Python runtime on a small VM, and both stop together on
SIGTERM or SIGINT. If either ends without one, because its app failed to
start, its port was taken, or anything else, the other is stopped cleanly
and the process exits with 3, uvicorn's own status for a failed start, so
compose's `restart: unless-stopped` brings both back rather than leaving
one half serving. Anything else uvicorn's CLI did (`--reload`, workers)
isn't needed in the container; for local work outside it, run
`uvicorn app.main:app --reload` and, if Kratos must reach the app,
`uvicorn app.internal:app --port 8001` next to it.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from collections.abc import Iterator

import uvicorn
from uvicorn.config import STARTUP_FAILURE

from .config import settings
from .observability import configure_logging

_logger = logging.getLogger("haputele.serve")


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signals to `main`: uvicorn installs its
    own handlers per server, and the second would replace the first's."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def servers(host: str, port: int) -> list[uvicorn.Server]:
    common = {"log_config": None, "server_header": False}
    return [
        _Server(uvicorn.Config("app.main:app", host=host, port=port, **common)),
        _Server(uvicorn.Config(
            "app.internal:app", host=settings.INTERNAL_HOST, port=settings.INTERNAL_PORT,
            **common,
        )),
    ]


def _name(server: uvicorn.Server) -> str:
    return f"{server.config.app} on {server.config.host}:{server.config.port}"


async def _run(server: uvicorn.Server) -> bool:
    """Serve until stopped; False if uvicorn gave up on a failed start.

    uvicorn exits the process (`sys.exit`) when an app's lifespan fails or
    its port is taken; caught here, so the other listener can be stopped
    cleanly rather than cancelled mid-request by the event loop's teardown.
    """
    try:
        await server.serve()
    except SystemExit:
        return False
    return True


async def _serve(all_servers: list[uvicorn.Server]) -> None:
    loop = asyncio.get_running_loop()
    signalled = False

    def stop(sig: int) -> None:
        nonlocal signalled
        signalled = True
        # A second signal forces the exit, as with plain uvicorn.
        for server in all_servers:
            server.handle_exit(sig, None)

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop, sig)
    try:
        tasks = {asyncio.create_task(_run(server)): server for server in all_servers}
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        # Whatever ended first, don't leave the other listener running.
        unasked = [tasks[task] for task in done] if not signalled else []
        for server in all_servers:
            server.should_exit = True
        await asyncio.wait(tasks)
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)

    failed = [server for task, server in tasks.items() if not task.result() or not server.started]
    for server in dict.fromkeys(failed + unasked):
        why = "failed to start" if server in failed else "stopped without a signal"
        _logger.error("listener %s %s; stopping the process", _name(server), why)
    if failed or unasked:
        sys.exit(STARTUP_FAILURE)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the public API and the internal listener.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    configure_logging()
    asyncio.run(_serve(servers(args.host, args.port)))


if __name__ == "__main__":
    main()
