"""Playwright against the running frontend (plan §5.4).

People are made over HTTP by the shared fixtures in ../conftest.py; only the
behaviour under test goes through the screens. pytest-playwright supplies
`page` and `new_context`; each context is a separate browser, with its own
cookies, like another computer.
"""
from __future__ import annotations

from collections.abc import Callable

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


@pytest.fixture(scope="session")
def base_url() -> str:
    wait_until_ready()
    return APP


@pytest.fixture
def another_browser(new_context: Callable[..., BrowserContext]) -> Callable[[], Page]:
    """A page in a browser of its own: another person, or the same person
    on another computer."""
    return lambda: new_context().new_page()
