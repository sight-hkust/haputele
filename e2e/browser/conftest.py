"""Playwright against the running frontend (plan §5.4).

People are made over HTTP by the shared fixtures in ../conftest.py; only the
behaviour under test goes through the screens. pytest-playwright supplies
`page` and `new_context`; each context is a separate browser, with its own
cookies, like another computer.
"""
from __future__ import annotations

import time
from collections.abc import Callable

import httpx
import pytest
from playwright.sync_api import BrowserContext, Page, expect

from stack import APP, wait_until_ready

# Sign-in crosses the app, Hydra and Kratos in several redirects.
expect.set_options(timeout=20_000)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """First-run setup goes first, before any test asks for a person: it
    needs a stack nobody has claimed, and `first_run` (../conftest.py)
    claims one over HTTP as soon as a person is needed."""
    items.sort(key=lambda item: item.get_closest_marker("claims_stack") is None)


def _wait_for_frontend(timeout: float = 120) -> None:
    """The frontend container has no healthcheck, so `up --wait` returns
    before `next start` listens. Wait until the sign-in page answers."""
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            r = httpx.get(f"{APP}/login", timeout=5)
            if r.status_code == 200:
                return
            last = f"{r.status_code}: {r.text[:200]}"
        except httpx.HTTPError as exc:
            last = repr(exc)
        time.sleep(1)
    raise RuntimeError(f"the frontend at {APP} isn't answering after {timeout}s: {last}")


@pytest.fixture(scope="session")
def base_url() -> str:
    wait_until_ready()
    _wait_for_frontend()
    return APP


@pytest.fixture
def another_browser(new_context: Callable[..., BrowserContext]) -> Callable[[], Page]:
    """A page in a browser of its own: another person, or the same person
    on another computer."""
    return lambda: new_context().new_page()
