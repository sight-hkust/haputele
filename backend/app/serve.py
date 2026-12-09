"""Run the public API and the internal listener in one process.

    python -m app.serve [--host 0.0.0.0] [--port 8000]

- `app.main:app` on `--host`:`--port` (8000), proxied by Caddy at `/api/*`;
- `app.internal:app` on INTERNAL_HOST:INTERNAL_PORT (0.0.0.0:8001), for
  Kratos's webhook and courier only, never proxied (plan §2.7).

One process, two uvicorn servers on one event loop: the internal listener
costs no second Python runtime on a small VM, and both stop together on
SIGTERM or SIGINT. Anything else uvicorn's CLI did (`--reload`, workers)
isn't needed in the container; for local work outside it, run
`uvicorn app.main:app --reload` and, if Kratos must reach the app,
`uvicorn app.internal:app --port 8001` next to it.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
from collections.abc import Iterator

import uvicorn

from .config import settings
from .observability import configure_logging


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


async def _serve(all_servers: list[uvicorn.Server]) -> None:
    loop = asyncio.get_running_loop()

    def stop(sig: int) -> None:
        # A second signal forces the exit, as with plain uvicorn.
        for server in all_servers:
            server.handle_exit(sig, None)

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop, sig)
    try:
        await asyncio.gather(*(server.serve() for server in all_servers))
    finally:
        # If one listener failed to start, don't leave the other running.
        for server in all_servers:
            server.should_exit = True


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the public API and the internal listener.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    configure_logging()
    asyncio.run(_serve(servers(args.host, args.port)))


if __name__ == "__main__":
    main()
