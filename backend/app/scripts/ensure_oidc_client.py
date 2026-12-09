"""Register the app's OAuth2 client with Hydra, idempotently (plan §2.6).

    python -m app.scripts.ensure_oidc_client

Run on every deploy by the one-shot `hydra-client` compose job, once Hydra
is healthy. `hydra import oauth2-client` can't do this: it fails when the
client exists. So this script:

- GETs /admin/clients/<OIDC_CLIENT_ID>;
- POSTs the client if it's missing;
- PUTs it if any setting differs, or if OIDC_CLIENT_SECRET no longer works.
  Hydra stores only a hash of the secret, so the script asks Hydra's token
  endpoint: with a made-up code, the right secret gets `invalid_grant` and a
  wrong one `invalid_client`.

Everything comes from the same settings `api` signs in with (config.py), so
the two can't disagree. Exits 1 on any failure, so a deploy waiting on the
job stops.

Deliberately not part of `api`'s entrypoint: that runs under `set -e`, and
`api` must start while Hydra is down, for everyone whose session is still
valid (§2.6).
"""
from __future__ import annotations

import base64
import sys
import time
from typing import Any
from urllib.parse import quote, quote_plus

import httpx

from app.config import settings


# Hydra may still be starting when the job runs outside compose.
_WAIT_SECONDS = 60
_LIST_FIELDS = ("grant_types", "response_types", "redirect_uris", "post_logout_redirect_uris")


def desired_client() -> dict[str, Any]:
    extra = [uri.strip() for uri in settings.OIDC_EXTRA_REDIRECT_URIS.split(",") if uri.strip()]
    return {
        "client_id": settings.OIDC_CLIENT_ID,
        "client_name": "HapuTele",
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        # openid only: no refresh tokens (D9) and nothing for an API.
        "scope": "openid",
        "redirect_uris": [settings.OIDC_REDIRECT_URI, *extra],
        "post_logout_redirect_uris": [settings.OIDC_POST_LOGOUT_REDIRECT_URI],
        "token_endpoint_auth_method": "client_secret_basic",
        # Hydra still asks; routers/auth.py accepts for this client (§2.2).
        "skip_consent": True,
        "skip_logout_consent": True,
    }


def differences(current: dict[str, Any], wanted: dict[str, Any]) -> list[str]:
    """The settings of `current` that aren't as `wanted`."""
    changed = []
    for name, value in wanted.items():
        have = current.get(name)
        if name in _LIST_FIELDS:
            if sorted(have or []) != sorted(value):
                changed.append(name)
        elif have != value:
            changed.append(name)
    return changed


def secret_works(public: httpx.Client) -> bool:
    """Whether Hydra accepts OIDC_CLIENT_SECRET, without a real code."""
    credentials = (
        f"{quote_plus(settings.OIDC_CLIENT_ID, safe='')}:"
        f"{quote_plus(settings.OIDC_CLIENT_SECRET, safe='')}"
    )
    response = public.post(
        "/oauth2/token",
        data={
            "grant_type": "authorization_code",
            "code": "ensure-oidc-client-probe",
            "redirect_uri": settings.OIDC_REDIRECT_URI,
            "code_verifier": "ensure-oidc-client-probe-" + "x" * 32,
        },
        headers={"Authorization": "Basic " + base64.b64encode(credentials.encode()).decode()},
    )
    try:
        body = response.json()
    except ValueError:
        body = None
    # Anything but Hydra's error object (a proxy's page, a JSON array) says
    # nothing about the secret, so it counts as not working: the client is
    # rewritten with the secret, which is safe.
    return isinstance(body, dict) and body.get("error") == "invalid_grant"


def ensure(admin: httpx.Client, public: httpx.Client) -> str:
    """Make Hydra's client match the settings. Returns what was done:
    `created`, `updated (…)` or `unchanged`. Raises on any failure."""
    if not settings.OIDC_CLIENT_SECRET:
        raise RuntimeError("OIDC_CLIENT_SECRET is empty")
    wanted = desired_client()
    path = f"/admin/clients/{quote(settings.OIDC_CLIENT_ID, safe='')}"
    body = {**wanted, "client_secret": settings.OIDC_CLIENT_SECRET}

    response = admin.get(path)
    if response.status_code == 404:
        created = admin.post("/admin/clients", json=body)
        if created.status_code != 201:
            raise RuntimeError(f"create → {created.status_code} {created.text[:300]}")
        return "created"
    if response.status_code != 200:
        raise RuntimeError(f"GET {path} → {response.status_code} {response.text[:300]}")

    changed = differences(response.json(), wanted)
    if not secret_works(public):
        changed.append("client_secret")
    if not changed:
        return "unchanged"
    updated = admin.put(path, json=body)
    if updated.status_code != 200:
        raise RuntimeError(f"update → {updated.status_code} {updated.text[:300]}")
    return f"updated ({', '.join(changed)})"


def _wait_for(admin: httpx.Client) -> None:
    deadline = time.monotonic() + _WAIT_SECONDS
    while True:
        try:
            if admin.get("/health/ready").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise RuntimeError(f"Hydra's admin API at {settings.HYDRA_ADMIN_URL} isn't ready")
        time.sleep(2)


def main() -> int:
    timeout = settings.IDENTITY_TIMEOUT_SECONDS
    with (
        httpx.Client(base_url=settings.HYDRA_ADMIN_URL.rstrip("/"), timeout=timeout) as admin,
        httpx.Client(
            base_url=settings.HYDRA_PUBLIC_INTERNAL_URL.rstrip("/"), timeout=timeout
        ) as public,
    ):
        try:
            _wait_for(admin)
            outcome = ensure(admin, public)
        except (RuntimeError, httpx.HTTPError, ValueError) as exc:
            print(f"[ensure_oidc_client] failed: {exc}", file=sys.stderr)
            return 1
    print(f"[ensure_oidc_client] {settings.OIDC_CLIENT_ID}: {outcome}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
