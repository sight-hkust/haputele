"""`safe_next`: where the callback may send the browser (#221, plan §5.2(h)).

Pure function tests, plus the end-to-end check that GET /auth/login stores
the sanitized value. The callback test (test_oidc_callback.py) checks the
redirect itself, which always carries the app's own origin.
"""
import pytest

from app.services.oidc import app_url, safe_next


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "//evil.example",
        "//evil.example/path",
        "/\\evil.example",
        "\\\\evil.example",
        "/\\/evil.example",
        "https://evil.example/",
        "http:/evil.example",
        "javascript:alert(1)",
        "data:text/html,hi",
        "evil.example",
        "healthworker/patients",
        "?next=/x",
        "#/x",
        " /healthworker",
        "/health\tworker",
        "/\t/evil.example",
        "/\n/evil.example",
        "/\r\n/evil.example",
        "/x\x00",
        "/x\x7f",
        "///evil.example",
        "/" + "a" * 3000,
    ],
)
def test_refused_values_fall_back_to_the_root(value):
    assert safe_next(value) == "/"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("/", "/"),
        ("/healthworker/patients", "/healthworker/patients"),
        ("/healthworker/appointments?bookFromQueue=1", "/healthworker/appointments?bookFromQueue=1"),
        ("/doctor/appointments/12#notes", "/doctor/appointments/12"),
        ("/admin/doctors/3?tab=profile&x=%2F%2Fevil", "/admin/doctors/3?tab=profile&x=%2F%2Fevil"),
        ("/a//b", "/a//b"),
        ("/%2F%2Fevil.example", "/%2F%2Fevil.example"),
    ],
)
def test_app_paths_are_kept(value, expected):
    assert safe_next(value) == expected


def test_the_origin_is_always_the_apps(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "OIDC_REDIRECT_URI", "https://clinic.example/api/auth/callback")
    for value in ("//evil.example", "/\\evil.example", "/doctor"):
        assert app_url(safe_next(value)).startswith("https://clinic.example/")


def test_login_stores_the_sanitized_next(client, initialized_system, fake_hydra):
    import jwt

    from app.config import settings
    from tests.fake_hydra import query_of, start

    location = start(client, "/\\evil.example").headers["location"]
    state = query_of(location)["state"]
    tx = jwt.decode(
        client.cookies.get(f"oidc_tx_{state[:16]}"), settings.JWT_SECRET, algorithms=["HS256"]
    )
    assert tx["next"] == "/"
