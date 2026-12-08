"""Cookie helpers for tests that hold more than one browser's session."""

# The cookie domain httpx files the server's Set-Cookie under for the
# TestClient's `http://testserver`. Cookies set by hand must use it too, or
# the jar ends up holding two `session` cookies once the server answers.
TEST_COOKIE_DOMAIN = "testserver.local"


def use_cookies(client, cookies: dict[str, str]) -> None:
    """Point the client's cookie jar at one browser's session."""
    client.cookies.clear()
    for name, value in cookies.items():
        client.cookies.set(name, value, domain=TEST_COOKIE_DOMAIN)
