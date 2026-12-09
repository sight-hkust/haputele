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


def sign_in(client, username: str) -> dict[str, str]:
    """Sign `client` in as an existing account without its password.

    Accounts created through the API since #220 have no local password
    (Kratos holds it), so tests mint the session and CSRF cookie pair a
    login would, from the account's current `session_version`. Returns the
    pair, so a test can hold several browsers' sessions.
    """
    from app.database import SessionLocal
    from app.models import Account
    from app.security import create_token, generate_csrf_token

    db = SessionLocal()
    try:
        account = db.get(Account, username)
        assert account is not None, f"no account {username!r}"
        token, _ = create_token(account.username, account.role, account.session_version)
    finally:
        db.close()
    cookies = {"session": token, "csrf_token": generate_csrf_token()}
    use_cookies(client, cookies)
    return cookies
