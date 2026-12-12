"""Institutions the SSO tests sign in with (plan §9), made through the app.

docker-compose.sso.yml gives Kratos one institution provider, `dev-clinic`,
which is the mock IdP (stack.MOCK_IDP). A provider belongs to one
institution at most (D20), so each test makes an institution of its own
with it, and the `clinic` fixture (conftest.py) removes it afterwards,
moving its accounts out first.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
import pytest

from people import Person, create_account, signed_in
from stack import (
    APP,
    E2E_DOMAIN,
    KRATOS_PUBLIC,
    MOCK_IDP,
    SSO_PROVIDER,
    Browser,
    Mailpit,
    address,
    unique,
)


@dataclass
class Clinic:
    id: str
    name: str
    slug: str
    domain: str
    # The sys-admin who made it, signed in, to change it.
    ops: Browser

    def member(self, mail: Mailpit) -> Person:
        """A health worker the sys-admin makes with an email at the
        institution's domain, which places the account there (§9.4)."""
        person = create_account(self.ops, "healthworker", mail, email=address("someone", self.domain))
        rows = self.ops.api("GET", "/accounts").json()
        row = next(r for r in rows if r["username"] == person.username)
        assert (row["institution"] or {}).get("id") == self.id, row
        return person

    def require_sso(self) -> None:
        """"Require sign-in with the institution", which signs its accounts out."""
        r = self.ops.api("PATCH", f"/institutions/{self.id}", json={"ssoRequired": True})
        assert r.status_code == 200 and r.json()["ssoRequired"], r.text


def sso_offered() -> bool:
    """Whether Kratos offers the mock IdP: the stack runs with
    docker-compose.sso.yml."""
    r = httpx.get(f"{KRATOS_PUBLIC}/self-service/login/api", timeout=10)
    r.raise_for_status()
    return any(
        node["group"] == "oidc" and node["attributes"].get("value") == SSO_PROVIDER
        for node in r.json()["ui"]["nodes"]
    )


def wait_for_idp(timeout: float = 60) -> None:
    """The mock IdP has no healthcheck, so `up --wait` doesn't wait for it."""
    url = f"{MOCK_IDP}/{SSO_PROVIDER}/.well-known/openid-configuration"
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            r = httpx.get(url, timeout=5)
            if r.status_code == 200:
                return
            last = f"{r.status_code}: {r.text[:200]}"
        except httpx.HTTPError as exc:
            last = repr(exc)
        time.sleep(1)
    raise RuntimeError(f"the mock IdP at {url} isn't answering after {timeout}s: {last}")


def create(ops: Browser) -> Clinic:
    """An institution with the mock IdP as its provider, under a name and
    a domain of its own."""
    _free_the_provider(ops)
    label = unique("clinic")
    domain = f"{label}.{E2E_DOMAIN}"
    r = ops.api("POST", "/institutions", json={
        "name": "Clinic " + label.removeprefix("clinic-"),
        "emailDomains": [domain],
        "kratosProviderIds": [SSO_PROVIDER],
    })
    assert r.status_code == 201, r.text
    body = r.json()
    return Clinic(id=body["id"], name=body["name"], slug=body["slug"], domain=domain, ops=ops)


def remove(ops: Browser, institution_id: str, domain: str) -> None:
    """Move its accounts to no institution, which unlinks them (§9.3),
    then delete it."""
    r = ops.api("GET", "/accounts")
    assert r.status_code == 200, r.text
    members = [row for row in r.json() if (row["institution"] or {}).get("id") == institution_id]
    # Check the whole roster before unlinking even one account. The worker
    # and its clinic have the same run id, including after an interrupted run.
    run = domain.split("-")[1]
    worker = re.compile(rf"someone\+{re.escape(run)}-[1-9][0-9]*@{re.escape(domain)}")
    if any(not worker.fullmatch(row["email"] or "") for row in members):
        pytest.fail(f"An account at {domain} was not made by this suite. Refusing cleanup.")
    for row in members:
        moved = ops.api("PATCH", f"/accounts/{row['username']}", json={"institutionId": None})
        assert moved.status_code == 200, moved.text
    r = ops.api("DELETE", f"/institutions/{institution_id}")
    assert r.status_code == 204, r.text


def _free_the_provider(ops: Browser) -> None:
    """Remove an institution an earlier run left holding the provider
    (stopped before its teardown). Never one this suite didn't make."""
    r = ops.api("GET", "/institutions")
    assert r.status_code == 200, r.text
    for institution in r.json():
        providers = [p["id"] for p in institution["kratosProviders"]]
        if SSO_PROVIDER not in providers:
            continue
        domains = institution["emailDomains"]
        label = re.fullmatch(r"Clinic ([0-9a-f]{6}-[1-9][0-9]*)", institution["name"])
        if (not label or providers != [SSO_PROVIDER]
                or domains != [f"clinic-{label[1]}.{E2E_DOMAIN}"]):
            pytest.fail(
                f"Institution {institution['name']} has the provider {SSO_PROVIDER}, which "
                "the SSO tests need for institutions of their own. Run them on a stack of "
                "their own (docs/E2E.md), or take the provider off it."
            )
        remove(ops, institution["id"], domains[0])


def in_app(url: str) -> bool:
    """Signed in: on an app page, not back on /login."""
    return url.startswith(APP) and not url.startswith(f"{APP}/login")


def link_and_accept(make: Callable[[], Browser], person: Person) -> str:
    """The person links an institution account (Account security's "Link"
    over HTTP) and signs in with it once, which makes the link theirs
    (`sso_link_accepted`, §9.3). Returns its subject at the IdP."""
    subject = unique("someone")
    owner = signed_in(make, person)
    assert owner.link(subject, email=person.email)["state"] == "success"
    landed = make().sso_sign_in(subject, email=person.email)
    assert in_app(landed.url), landed
    return subject
