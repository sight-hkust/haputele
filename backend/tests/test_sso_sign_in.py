"""Signing in with an institution (#262, plan §9.3, §9.4).

Discovery: GET /auth/sso/discover?email= and GET /auth/sso/institutions,
public, offering only providers the (fake) Kratos has configured, and going
by an email's domain alone.

Enforcement: the callback (routers/auth.py) refuses an account whose
institution requires SSO unless the ID token's `amr` includes `oidc` and
every link the identity holds is to one of the institution's providers, at
least one. Kratos's links come from the fake identity provider; the ID
token from the fake Hydra (tests/fake_hydra.py).
"""
from __future__ import annotations

import uuid

import pytest

from app.database import SessionLocal
from app.models import Account, AuthEvent, Institution
from app.services.identity import FakeIdentity
from tests.fake_hydra import query_of, sign_in


# ── helpers ──────────────────────────────────────────────────────────


def _institution(
    name: str, *, domains: list[str], providers: list[str], sso_required: bool = False,
) -> Institution:
    db = SessionLocal()
    try:
        institution = Institution(
            name=name,
            slug=name.lower().replace(" ", "-"),
            email_domains=domains,
            kratos_provider_ids=providers,
            sso_required=sso_required,
        )
        db.add(institution)
        db.commit()
        db.refresh(institution)
        db.expunge(institution)
        return institution
    finally:
        db.close()


def _account(
    identity, username: str, *, role: str = "healthworker",
    institution: Institution | None = None, links: list[str] | None = None,
) -> uuid.UUID:
    """An account, and its identity in the fake Kratos holding `links`."""
    identity_id = uuid.uuid4()
    email = f"{username}@clinic.example"
    identity.identities[identity_id] = FakeIdentity(email=email, oidc_links=list(links or []))
    db = SessionLocal()
    try:
        db.add(Account(
            username=username, role=role, email=email, kratos_identity_id=identity_id,
            institution_id=institution.id if institution else None,
        ))
        db.commit()
    finally:
        db.close()
    return identity_id


def _refusals(identity_id: uuid.UUID) -> list[str | None]:
    """The refusals recorded for this identity (auth_events outlives a
    test's wipe; identities are new each time)."""
    db = SessionLocal()
    try:
        return [
            e.reason for e in db.query(AuthEvent).filter(
                AuthEvent.kratos_identity_id == identity_id, AuthEvent.event == "sign_in_refused",
            )
        ]
    finally:
        db.close()


def _signed_in(response, client, username: str) -> None:
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "http://testserver/", response.headers["location"]
    assert client.get("/auth/me").json()["username"] == username


def _refused(response) -> dict[str, str]:
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith("http://testserver/login?"), location
    return query_of(location)


@pytest.fixture
def clinic(identity, initialized_system) -> Institution:
    """Dev Clinic: `clinic.example`, provider `dev-clinic`, which Kratos
    offers, and "SSO required" on."""
    identity.oidc_providers = {"dev-clinic", "other-clinic"}
    return _institution(
        "Dev Clinic", domains=["clinic.example"], providers=["dev-clinic"], sso_required=True,
    )


# ── GET /auth/sso/discover ───────────────────────────────────────────


def test_discovery_finds_the_institution_for_the_emails_domain(client, clinic):
    r = client.get("/auth/sso/discover", params={"email": "Someone@Clinic.Example"})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "institution": {"name": "Dev Clinic", "slug": "dev-clinic"},
        "providerId": "dev-clinic",
    }
    # The address is in the URL.
    assert r.headers["cache-control"] == "no-store"


def test_discovery_offers_the_first_provider_kratos_has(client, identity, initialized_system):
    identity.oidc_providers = {"lgh-new"}
    _institution("Lanka General", domains=["lgh.lk"], providers=["lgh-old", "lgh-new"])
    r = client.get("/auth/sso/discover", params={"email": "a@lgh.lk"})
    assert r.json()["providerId"] == "lgh-new"


@pytest.mark.parametrize("email", [
    "someone@elsewhere.example",
    # Exact domains only, as for a new account.
    "someone@mail.clinic.example",
])
def test_discovery_without_a_match(client, clinic, email):
    r = client.get("/auth/sso/discover", params={"email": email})
    assert r.status_code == 200, r.text
    assert r.json() == {"institution": None, "providerId": None}


def test_an_institution_whose_provider_kratos_lacks_isnt_offered(client, identity, initialized_system):
    identity.oidc_providers = {"someone-else"}
    _institution("Dev Clinic", domains=["clinic.example"], providers=["dev-clinic"])
    _institution("No Provider", domains=["none.example"], providers=[])
    for email in ("a@clinic.example", "a@none.example"):
        r = client.get("/auth/sso/discover", params={"email": email})
        assert r.json() == {"institution": None, "providerId": None}, email
    assert client.get("/auth/sso/institutions").json() == []


def test_with_kratos_down_nothing_is_offered(client, identity, clinic):
    identity.fail.add("configured_oidc_providers")
    r = client.get("/auth/sso/discover", params={"email": "a@clinic.example"})
    assert r.status_code == 200, r.text
    assert r.json() == {"institution": None, "providerId": None}
    assert client.get("/auth/sso/institutions").json() == []


@pytest.mark.parametrize("email", [
    "clinic.example",
    "@clinic.example",
    "someone@",
    "someone@clinic",
    "someone@ex ample.com",
    "someone@haputele.local",
    "a@" + "x" * 64 + ".lk",
    "a@" + "x" * 320 + ".lk",
])
def test_discovery_refuses_what_isnt_an_email(client, clinic, email):
    r = client.get("/auth/sso/discover", params={"email": email})
    assert r.status_code == 422, r.text
    if len(email) <= 320:
        assert r.json()["detail"]["error"] == "email_invalid"


def test_discovery_needs_an_email(client, clinic):
    assert client.get("/auth/sso/discover").status_code == 422


def test_discovery_never_says_whether_an_account_exists(client, identity, clinic):
    """It goes by the domain alone: an address with an account and one
    without get the same answer, and accounts aren't read."""
    _account(identity, "someone", institution=clinic)
    known = client.get("/auth/sso/discover", params={"email": "someone@clinic.example"})
    unknown = client.get("/auth/sso/discover", params={"email": "nobody@clinic.example"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    assert [c for c in identity.calls if c[0] != "configured_oidc_providers"] == []


def test_discovery_needs_no_session(client, clinic):
    """The login page asks before anyone is signed in."""
    client.cookies.clear()
    assert client.get("/auth/sso/discover", params={"email": "a@clinic.example"}).status_code == 200
    assert client.get("/auth/sso/institutions").status_code == 200


# ── GET /auth/sso/institutions ───────────────────────────────────────


def test_the_list_has_every_institution_kratos_can_sign_in_with(client, identity, initialized_system):
    identity.oidc_providers = {"zeta-idp", "alpha-b"}
    _institution("Zeta Hospital", domains=["zeta.example"], providers=["zeta-idp"])
    _institution("alpha clinic", domains=[], providers=["alpha-a", "alpha-b"])
    _institution("Not Deployed", domains=["nd.example"], providers=["nd-idp"])
    _institution("No Provider", domains=["np.example"], providers=[])
    r = client.get("/auth/sso/institutions")
    assert r.status_code == 200, r.text
    assert r.json() == [
        {"name": "alpha clinic", "slug": "alpha-clinic", "providerId": "alpha-b"},
        {"name": "Zeta Hospital", "slug": "zeta-hospital", "providerId": "zeta-idp"},
    ]


# ── the callback: "SSO required" ─────────────────────────────────────


def test_a_password_sign_in_is_refused_where_sso_is_required(
    client, identity, fake_hydra, clinic,
):
    identity_id = _account(identity, "someone", institution=clinic, links=["dev-clinic:sub-1"])
    fake_hydra.claims = {"amr": ["password"]}

    r = sign_in(client, fake_hydra, str(identity_id), next_path="/healthworker/queue")

    assert _refused(r) == {
        "error": "sso_required", "institution": "dev-clinic", "next": "/healthworker/queue",
    }
    assert client.cookies.get("session") is None
    assert _refusals(identity_id) == ["sso_required"]
    # The Kratos and Hydra sessions end, so the next try asks again.
    assert ("revoke_sessions", identity_id) in identity.calls


def test_an_sso_sign_in_through_its_own_provider_goes_through(
    client, identity, fake_hydra, clinic,
):
    identity_id = _account(identity, "someone", institution=clinic, links=["dev-clinic:sub-1"])
    fake_hydra.claims = {"amr": ["oidc"]}
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert ("oidc_links", identity_id) in identity.calls
    assert _refusals(identity_id) == []


def test_a_link_to_another_institutions_provider_is_refused(client, identity, fake_hydra, clinic):
    """Neither Hydra nor the ID token says which provider signed in, so a
    link to another institution's provider could have been the one."""
    _institution("Other Clinic", domains=["other.example"], providers=["other-clinic"])
    fake_hydra.claims = {"amr": ["oidc"]}
    both = _account(
        identity, "both", institution=clinic, links=["dev-clinic:sub-1", "other-clinic:sub-2"],
    )
    other = _account(identity, "other", institution=clinic, links=["other-clinic:sub-3"])

    for username, identity_id in (("both", both), ("other", other)):
        client.cookies.clear()
        r = sign_in(client, fake_hydra, str(identity_id))
        assert _refused(r) == {"error": "sso_required", "institution": "dev-clinic"}, username
        assert _refusals(identity_id) == ["sso_required"]


@pytest.mark.parametrize("links", [[], ["dev-clinic"], ["dev-clinic:"]], ids=["none", "no-subject", "empty-subject"])
def test_an_identity_without_a_proper_link_is_refused(client, identity, fake_hydra, clinic, links):
    identity_id = _account(identity, "someone", institution=clinic, links=links)
    fake_hydra.claims = {"amr": ["oidc"]}
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _refused(r)["error"] == "sso_required"


@pytest.mark.parametrize("amr", [["password"], [], "oidc", None], ids=["password", "empty", "a-string", "none"])
def test_without_oidc_in_amr_it_is_refused_whatever_the_links(
    client, identity, fake_hydra, clinic, amr,
):
    identity_id = _account(identity, "someone", institution=clinic, links=["dev-clinic:sub-1"])
    fake_hydra.claims = {"amr": amr}
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _refused(r)["error"] == "sso_required"


def test_oidc_alongside_another_method_is_enough(client, identity, fake_hydra, clinic):
    identity_id = _account(identity, "someone", institution=clinic, links=["dev-clinic:sub-1"])
    fake_hydra.claims = {"amr": ["password", "oidc"]}
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")


def test_kratos_not_answering_refuses_as_unavailable(client, identity, fake_hydra, clinic):
    """Fail closed: without the links, the sign-in can't be shown to be
    the institution's."""
    identity_id = _account(identity, "someone", institution=clinic, links=["dev-clinic:sub-1"])
    identity.fail.add("oidc_links")
    fake_hydra.claims = {"amr": ["oidc"]}
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _refused(r) == {"error": "identity_unavailable"}
    assert client.cookies.get("session") is None
    assert _refusals(identity_id) == ["identity_unavailable"]


def test_the_sys_admin_is_never_held_to_it(client, identity, fake_hydra, clinic):
    """The API never gives the sys-admin an institution (#261); even if
    one were set behind its back, its password still signs it in."""
    identity_id = _account(identity, "ops", role="sys-admin", institution=clinic)
    fake_hydra.claims = {"amr": ["password"]}
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "ops")
    assert ("oidc_links", identity_id) not in identity.calls


def test_an_institution_without_sso_required_is_unaffected(client, identity, fake_hydra, initialized_system):
    identity.oidc_providers = {"dev-clinic"}
    clinic = _institution("Dev Clinic", domains=["clinic.example"], providers=["dev-clinic"])
    fake_hydra.claims = {"amr": ["password"]}
    unlinked = _account(identity, "unlinked", institution=clinic)
    elsewhere = _account(identity, "elsewhere", institution=clinic, links=["other-clinic:x"])
    for username, identity_id in (("unlinked", unlinked), ("elsewhere", elsewhere)):
        client.cookies.clear()
        _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, username)
    assert not [c for c in identity.calls if c[0] == "oidc_links"]


def test_an_account_without_an_institution_is_unaffected(client, identity, fake_hydra, clinic):
    identity_id = _account(identity, "someone")
    fake_hydra.claims = {"amr": ["password"]}
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert not [c for c in identity.calls if c[0] == "oidc_links"]


def test_the_gate_comes_first(client, identity, fake_hydra, clinic):
    """A disabled account is told it's disabled, not to use its institution."""
    from datetime import datetime, timezone

    identity_id = _account(identity, "someone", institution=clinic)
    db = SessionLocal()
    try:
        db.get(Account, "someone").disabled_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()
    fake_hydra.claims = {"amr": ["password"]}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "account_disabled"
