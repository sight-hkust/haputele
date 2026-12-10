"""Signing in with an institution (#262, plan §9.3, §9.4).

Discovery: GET /auth/sso/discover?domain= and GET /auth/sso/institutions,
public, offering only providers the (fake) Kratos has configured, and going
by an email's domain alone.

The callback (routers/auth.py, services/institutions.check_sign_in):
- accepts an account's first institution link: an SSO sign-in by an
  account with none accepted, whose identity holds exactly one link and
  that one is its institution's;
- refuses an account whose institution requires SSO unless the ID token's
  `amr` includes `oidc` and every link the identity holds, at least one,
  is accepted and its institution's (else `sso_link_unrecognised`);
- without `oidc`, refuses by the links the identity holds now (#263): none
  is `sso_link_needed` (`sso_required` if Kratos offers none of the
  institution's providers), one of its institution's that is accepted or
  can be on first use is `sso_required`, anything else
  `sso_link_unrecognised`;
- ends only that sign-in's sessions when it refuses so, `sso_link_needed`
  too: the person signs in to Kratos again to link.

Resetting: POST /accounts/{username}/reset-institution-sign-in and its
doctor twin remove the identity's links, forget the accepted ones and end
every session. Moving an account to another institution (or none) resets
its links too, and moving it into one that requires SSO signs it out.

Linking (#263): GET /auth/kratos/institution names the institution of the
account whose Kratos session the browser's cookie holds, and nobody else's.

Kratos's links come from the fake identity provider; the ID token from the
fake Hydra (tests/fake_hydra.py).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from app.database import SessionLocal
from app.models import Account, AuthEvent, Doctor, Institution
from app.services.identity import SESSION_COOKIE, FakeIdentity
from tests.cookies import TEST_COOKIE_DOMAIN
from tests.cookies import sign_in as signed_in_as
from tests.cookies import use_cookies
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
    accepted: list[str] | None = None,
) -> uuid.UUID:
    """An account that has accepted `accepted`, and its identity in the
    fake Kratos holding `links`."""
    identity_id = uuid.uuid4()
    email = f"{username}@clinic.example"
    identity.identities[identity_id] = FakeIdentity(email=email, oidc_links=list(links or []))
    db = SessionLocal()
    try:
        db.add(Account(
            username=username, role=role, email=email, kratos_identity_id=identity_id,
            institution_id=institution.id if institution else None,
            sso_links=list(accepted or []),
        ))
        db.commit()
    finally:
        db.close()
    return identity_id


def _accepted(username: str) -> list[str]:
    db = SessionLocal()
    try:
        return list(db.get(Account, username).sso_links)
    finally:
        db.close()


def _events(identity_id: uuid.UUID, event: str) -> list[AuthEvent]:
    """This identity's `event`s (auth_events outlives a test's wipe;
    identities are new each time)."""
    db = SessionLocal()
    try:
        found = db.query(AuthEvent).filter(
            AuthEvent.kratos_identity_id == identity_id, AuthEvent.event == event,
        ).order_by(AuthEvent.id).all()
        for e in found:
            db.expunge(e)
        return found
    finally:
        db.close()


def _refusals(identity_id: uuid.UUID) -> list[str | None]:
    return [e.reason for e in _events(identity_id, "sign_in_refused")]


def _signed_in(response, client, username: str) -> None:
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "http://testserver/", response.headers["location"]
    assert client.get("/auth/me").json()["username"] == username


def _refused(response) -> dict[str, str]:
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith("http://testserver/login?"), location
    return query_of(location)


def _sso(fake_hydra, sid: str = "sid-1") -> None:
    fake_hydra.claims = {"amr": ["oidc"], "sid": sid}


def _calls(identity, method: str) -> list:
    return [arg for name, arg in identity.calls if name == method]


@pytest.fixture
def clinic(identity, initialized_system) -> Institution:
    """Dev Clinic: `clinic.example`, provider `dev-clinic`, which Kratos
    offers, and "SSO required" on."""
    identity.oidc_providers = {"dev-clinic", "other-clinic"}
    return _institution(
        "Dev Clinic", domains=["clinic.example"], providers=["dev-clinic"], sso_required=True,
    )


@pytest.fixture
def open_clinic(identity, initialized_system) -> Institution:
    """Dev Clinic without "SSO required"."""
    identity.oidc_providers = {"dev-clinic", "other-clinic"}
    return _institution("Dev Clinic", domains=["clinic.example"], providers=["dev-clinic"])


# ── GET /auth/sso/discover ───────────────────────────────────────────


def test_discovery_finds_the_institution_for_a_domain(client, clinic):
    r = client.get("/auth/sso/discover", params={"domain": "Clinic.Example"})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "institution": {"name": "Dev Clinic", "slug": "dev-clinic"},
        "providerId": "dev-clinic",
    }
    assert r.headers["cache-control"] == "no-store"


def test_discovery_offers_the_first_provider_kratos_has(client, identity, initialized_system):
    identity.oidc_providers = {"lgh-new"}
    _institution("Lanka General", domains=["lgh.lk"], providers=["lgh-old", "lgh-new"])
    r = client.get("/auth/sso/discover", params={"domain": "lgh.lk"})
    assert r.json()["providerId"] == "lgh-new"


@pytest.mark.parametrize("domain", [
    "elsewhere.example",
    # Exact domains only, as for a new account.
    "mail.clinic.example",
])
def test_discovery_without_a_match(client, clinic, domain):
    r = client.get("/auth/sso/discover", params={"domain": domain})
    assert r.status_code == 200, r.text
    assert r.json() == {"institution": None, "providerId": None}


def test_an_institution_whose_provider_kratos_lacks_isnt_offered(client, identity, initialized_system):
    identity.oidc_providers = {"someone-else"}
    _institution("Dev Clinic", domains=["clinic.example"], providers=["dev-clinic"])
    _institution("No Provider", domains=["none.example"], providers=[])
    for domain in ("clinic.example", "none.example"):
        r = client.get("/auth/sso/discover", params={"domain": domain})
        assert r.json() == {"institution": None, "providerId": None}, domain
    assert client.get("/auth/sso/institutions").json() == []


def test_with_kratos_down_nothing_is_offered(client, identity, clinic):
    identity.fail.add("configured_oidc_providers")
    r = client.get("/auth/sso/discover", params={"domain": "clinic.example"})
    assert r.status_code == 200, r.text
    assert r.json() == {"institution": None, "providerId": None}
    assert client.get("/auth/sso/institutions").json() == []


@pytest.mark.parametrize("domain", [
    # An address, not its domain: the page never sends one.
    "someone@clinic.example",
    "clinic",
    "ex ample.com",
    "haputele.local",
    "x" * 64 + ".lk",
])
def test_discovery_refuses_what_isnt_a_domain(client, clinic, domain):
    r = client.get("/auth/sso/discover", params={"domain": domain})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["error"] == "domain_invalid"


@pytest.mark.parametrize("params", [{}, {"domain": ""}, {"domain": "x" * 300 + ".lk"}])
def test_discovery_needs_a_domain_of_a_sensible_length(client, clinic, params):
    assert client.get("/auth/sso/discover", params=params).status_code == 422


def test_discovery_never_reads_accounts(client, identity, clinic):
    """It goes by the domain alone, so it can't say whether anyone at it
    has an account."""
    _account(identity, "someone", institution=clinic)
    r = client.get("/auth/sso/discover", params={"domain": "clinic.example"})
    assert r.status_code == 200
    assert [c for c in identity.calls if c[0] != "configured_oidc_providers"] == []


def test_discovery_needs_no_session(client, clinic):
    """The login page asks before anyone is signed in."""
    client.cookies.clear()
    assert client.get("/auth/sso/discover", params={"domain": "clinic.example"}).status_code == 200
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


# ── the callback: accepting the first link ───────────────────────────


def test_the_first_sso_sign_in_accepts_its_one_link(client, identity, fake_hydra, clinic):
    identity_id = _account(identity, "someone", institution=clinic, links=["dev-clinic:sub-1"])
    _sso(fake_hydra)
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == ["dev-clinic:sub-1"]
    [accepted] = _events(identity_id, "sso_link_accepted")
    assert accepted.detail == {"institution_id": str(clinic.id), "provider": "dev-clinic"}


def test_a_link_is_accepted_before_sso_is_required(client, identity, fake_hydra, open_clinic):
    """Staff who link and sign in before the requirement is turned on are
    already known when it is."""
    identity_id = _account(identity, "someone", institution=open_clinic, links=["dev-clinic:sub-1"])
    fake_hydra.claims = {"amr": ["password"]}
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    # A password sign-in proves nothing about the link, and costs no call.
    assert _accepted("someone") == []
    assert _calls(identity, "oidc_links") == []

    client.cookies.clear()
    _sso(fake_hydra)
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == ["dev-clinic:sub-1"]

    # Once one is accepted, an institution that doesn't require its
    # sign-in has nothing more to ask Kratos.
    calls = len(_calls(identity, "oidc_links"))
    client.cookies.clear()
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert len(_calls(identity, "oidc_links")) == calls


@pytest.mark.parametrize("links", [
    ["dev-clinic:sub-1", "dev-clinic:sub-2"],
    ["other-clinic:sub-1"],
    ["dev-clinic"],
], ids=["two", "another-institutions", "malformed"])
def test_nothing_is_accepted_but_one_link_of_the_institutions(
    client, identity, fake_hydra, open_clinic, links,
):
    identity_id = _account(identity, "someone", institution=open_clinic, links=links)
    _sso(fake_hydra)
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == []
    assert _events(identity_id, "sso_link_accepted") == []


def test_kratos_down_without_the_requirement_still_signs_in(client, identity, fake_hydra, open_clinic):
    """Only accepting a link needs Kratos then: it waits for a later sign-in."""
    identity_id = _account(identity, "someone", institution=open_clinic, links=["dev-clinic:sub-1"])
    identity.fail.add("oidc_links")
    _sso(fake_hydra)
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == []


def test_an_account_without_an_institution_accepts_nothing(client, identity, fake_hydra, clinic):
    identity_id = _account(identity, "someone", links=["dev-clinic:sub-1"])
    for amr in (["password"], ["oidc"]):
        client.cookies.clear()
        fake_hydra.claims = {"amr": amr}
        _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _calls(identity, "oidc_links") == []
    assert _accepted("someone") == []


# ── the callback: "SSO required" ─────────────────────────────────────


def test_a_password_sign_in_is_refused_where_sso_is_required(
    client, identity, fake_hydra, clinic,
):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:sub-1"], accepted=["dev-clinic:sub-1"],
    )
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1"}

    r = sign_in(client, fake_hydra, str(identity_id), next_path="/healthworker/queue")

    assert _refused(r) == {
        "error": "sso_required", "institution": "dev-clinic", "next": "/healthworker/queue",
    }
    assert client.cookies.get("session") is None
    assert _refusals(identity_id) == ["sso_required"]
    # Which refusal goes by the links held now (#263): one call.
    assert _calls(identity, "oidc_links") == [identity_id]


def test_a_refusal_ends_only_that_sign_ins_sessions(client, identity, fake_hydra, clinic):
    """Anyone with the password can cause it, so it mustn't sign the owner
    out everywhere: Hydra's login session for this sign-in and this
    browser's Kratos session end, and nothing else."""
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:sub-1"], accepted=["dev-clinic:sub-1"],
    )
    this_browser = identity.sign_in_browser(identity_id)
    owners_browser = identity.sign_in_browser(identity_id)
    client.cookies.set(SESSION_COOKIE, this_browser, domain=TEST_COOKIE_DOMAIN)
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-this"}

    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_required"

    assert identity.ended_login_sessions == ["sid-this"]
    assert this_browser not in identity.browser_sessions
    assert owners_browser in identity.browser_sessions
    assert _calls(identity, "revoke_sessions") == []


def test_ending_this_sign_in_is_best_effort(client, identity, fake_hydra, clinic):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:sub-1"], accepted=["dev-clinic:sub-1"],
    )
    identity.fail.update({"end_login_session", "end_browser_session"})
    client.cookies.set(SESSION_COOKIE, "some-cookie", domain=TEST_COOKIE_DOMAIN)
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_required"
    assert _refusals(identity_id) == ["sso_required"]


def test_an_sso_sign_in_through_an_accepted_link_goes_through(
    client, identity, fake_hydra, clinic,
):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:sub-1"], accepted=["dev-clinic:sub-1"],
    )
    _sso(fake_hydra)
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _calls(identity, "oidc_links") == [identity_id]
    assert _refusals(identity_id) == []
    assert _events(identity_id, "sso_link_accepted") == []


def test_where_sso_is_required_the_first_link_is_accepted_and_goes_through(
    client, identity, fake_hydra, clinic,
):
    """Trust on first use (plan §9.3)."""
    identity_id = _account(identity, "someone", institution=clinic, links=["dev-clinic:sub-1"])
    _sso(fake_hydra)
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == ["dev-clinic:sub-1"]


def test_a_second_link_is_refused(client, identity, fake_hydra, clinic):
    """The attack: someone with the password links their own institution
    account in Kratos's settings flow (a privileged session needs only the
    password), then signs in with it. Every link is the institution's, but
    one isn't the account's."""
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:owner", "dev-clinic:intruder"], accepted=["dev-clinic:owner"],
    )
    _sso(fake_hydra)
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _refused(r) == {"error": "sso_link_unrecognised"}
    assert client.cookies.get("session") is None
    assert _refusals(identity_id) == ["sso_link_unrecognised"]
    assert _accepted("someone") == ["dev-clinic:owner"]
    assert identity.ended_login_sessions == ["sid-1"]
    assert _calls(identity, "revoke_sessions") == []


@pytest.mark.parametrize("links, accepted", [
    # The owner's link removed and another put in its place.
    (["dev-clinic:intruder"], ["dev-clinic:owner"]),
    # Two links and none accepted yet: which is the owner's?
    (["dev-clinic:a", "dev-clinic:b"], []),
    # A link to another institution's provider, beside the accepted one.
    (["dev-clinic:owner", "other-clinic:x"], ["dev-clinic:owner"]),
    # Another institution's provider alone: never accepted.
    (["other-clinic:x"], []),
    # Accepted once, but the provider isn't the institution's any more.
    (["old-idp:owner"], ["old-idp:owner"]),
    # Not a `<provider>:<subject>` link.
    (["dev-clinic"], []),
    (["dev-clinic:"], []),
], ids=["replaced", "two-none-accepted", "other-provider-beside", "other-provider",
        "provider-dropped", "no-subject", "empty-subject"])
def test_a_link_not_accepted_or_not_the_institutions_is_refused(
    client, identity, fake_hydra, clinic, links, accepted,
):
    identity_id = _account(
        identity, "someone", institution=clinic, links=links, accepted=accepted,
    )
    _sso(fake_hydra)
    assert _refused(sign_in(client, fake_hydra, str(identity_id))) == {
        "error": "sso_link_unrecognised",
    }
    assert _accepted("someone") == accepted


def test_an_identity_without_a_link_is_told_to_use_its_institution(
    client, identity, fake_hydra, clinic,
):
    identity_id = _account(identity, "someone", institution=clinic, accepted=["dev-clinic:sub-1"])
    _sso(fake_hydra)
    assert _refused(sign_in(client, fake_hydra, str(identity_id))) == {
        "error": "sso_required", "institution": "dev-clinic",
    }


@pytest.mark.parametrize("amr", [["password"], [], "oidc", None], ids=["password", "empty", "a-string", "none"])
def test_without_oidc_in_amr_it_is_refused_whatever_the_links(
    client, identity, fake_hydra, clinic, amr,
):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:sub-1"], accepted=["dev-clinic:sub-1"],
    )
    fake_hydra.claims = {"amr": amr}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_required"


def test_oidc_alongside_another_method_is_enough(client, identity, fake_hydra, clinic):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:sub-1"], accepted=["dev-clinic:sub-1"],
    )
    fake_hydra.claims = {"amr": ["password", "oidc"]}
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")


def test_kratos_not_answering_refuses_as_unavailable(client, identity, fake_hydra, clinic):
    """Fail closed: without the links, the sign-in can't be shown to be
    the account's. Only this sign-in's sessions end."""
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:sub-1"], accepted=["dev-clinic:sub-1"],
    )
    identity.fail.add("oidc_links")
    _sso(fake_hydra)
    r = sign_in(client, fake_hydra, str(identity_id))
    assert _refused(r) == {"error": "identity_unavailable"}
    assert client.cookies.get("session") is None
    assert _refusals(identity_id) == ["identity_unavailable"]
    assert identity.ended_login_sessions == ["sid-1"]
    assert _calls(identity, "revoke_sessions") == []


def test_the_sys_admin_is_never_held_to_it(client, identity, fake_hydra, clinic):
    """The API never gives the sys-admin an institution (#261); even if
    one were set behind its back, its password still signs it in."""
    identity_id = _account(identity, "ops", role="sys-admin", institution=clinic)
    for amr in (["password"], ["oidc"]):
        client.cookies.clear()
        fake_hydra.claims = {"amr": amr}
        _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "ops")
    assert _calls(identity, "oidc_links") == []


def test_an_institution_without_sso_required_refuses_nothing(
    client, identity, fake_hydra, open_clinic,
):
    fake_hydra.claims = {"amr": ["password"]}
    unlinked = _account(identity, "unlinked", institution=open_clinic)
    elsewhere = _account(identity, "elsewhere", institution=open_clinic, links=["other-clinic:x"])
    for username, identity_id in (("unlinked", unlinked), ("elsewhere", elsewhere)):
        client.cookies.clear()
        _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, username)
    _sso(fake_hydra)
    intruded = _account(
        identity, "intruded", institution=open_clinic,
        links=["dev-clinic:owner", "dev-clinic:intruder"], accepted=["dev-clinic:owner"],
    )
    client.cookies.clear()
    _signed_in(sign_in(client, fake_hydra, str(intruded)), client, "intruded")


def test_the_gate_comes_first_and_ends_every_session(client, identity, fake_hydra, clinic):
    """A disabled account is told it's disabled, not to use its
    institution, and the gate's refusals still end all its sessions."""
    identity_id = _account(identity, "someone", institution=clinic)
    db = SessionLocal()
    try:
        db.get(Account, "someone").disabled_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()
    fake_hydra.claims = {"amr": ["password"]}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "account_disabled"
    assert _calls(identity, "revoke_sessions") == [identity_id]


# ── the callback: linking first (#263) ───────────────────────────────


@pytest.mark.parametrize("accepted", [[], ["dev-clinic:sub-1"]], ids=["never", "unlinked-since"])
def test_a_password_sign_in_holding_no_link_is_sent_to_link(
    client, identity, fake_hydra, clinic, accepted,
):
    """An account whose institution requires SSO and whose identity holds
    no link now (never linked, reset, moved, or unlinked in Account
    security since its link was accepted) can't sign in with its
    institution: `sso_link_needed`. Like the other refusals it ends only
    this sign-in's sessions, Hydra's and this browser's Kratos one, so a
    shared computer doesn't keep them; the person signs in to Kratos again
    to link."""
    identity_id = _account(identity, "someone", institution=clinic, accepted=accepted)
    this_browser = identity.sign_in_browser(identity_id)
    owners_browser = identity.sign_in_browser(identity_id)
    client.cookies.set(SESSION_COOKIE, this_browser, domain=TEST_COOKIE_DOMAIN)
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-this"}

    r = sign_in(client, fake_hydra, str(identity_id), next_path="/healthworker/queue")

    assert _refused(r) == {
        "error": "sso_link_needed", "institution": "dev-clinic", "next": "/healthworker/queue",
    }
    assert client.cookies.get("session") is None
    assert _refusals(identity_id) == ["sso_link_needed"]
    assert identity.ended_login_sessions == ["sid-this"]
    assert this_browser not in identity.browser_sessions
    assert owners_browser in identity.browser_sessions
    assert _calls(identity, "revoke_sessions") == []
    assert _calls(identity, "oidc_links") == [identity_id]
    assert _accepted("someone") == accepted


def test_with_no_provider_kratos_offers_nobody_is_sent_to_link(
    client, identity, fake_hydra, clinic,
):
    """Nothing could be linked (the institution's provider isn't loaded in
    Kratos): `sso_required`, whose page says to ask an administrator, not a
    trip to Account security that can't link."""
    identity.oidc_providers = {"other-clinic"}
    identity_id = _account(identity, "someone", institution=clinic)
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id))) == {
        "error": "sso_required", "institution": "dev-clinic",
    }
    assert identity.ended_login_sessions == ["sid-1"]


def test_if_kratos_wont_say_which_providers_it_has_it_sends_them_to_link(
    client, identity, fake_hydra, clinic,
):
    """Account security says so if nothing can be linked there after all."""
    identity.fail.add("configured_oidc_providers")
    identity_id = _account(identity, "someone", institution=clinic)
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_link_needed"


def test_linked_but_never_used_is_sso_required_not_sent_to_link_again(
    client, identity, fake_hydra, clinic,
):
    """One link, to the institution's provider, not accepted yet: the
    person has linked and should sign in with it, which accepts it. Sending
    them to link again would loop."""
    identity_id = _account(identity, "someone", institution=clinic, links=["dev-clinic:sub-1"])
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id), next_path="/x")) == {
        "error": "sso_required", "institution": "dev-clinic", "next": "/x",
    }
    assert identity.ended_login_sessions == ["sid-1"]
    assert _accepted("someone") == []


@pytest.mark.parametrize("links, accepted", [
    (["other-clinic:x"], []),
    (["dev-clinic:a", "dev-clinic:b"], []),
    (["dev-clinic:a", "other-clinic:x"], []),
    (["dev-clinic"], []),
    # Unlinked in Account security, then another institution account linked.
    (["dev-clinic:another"], ["dev-clinic:sub-1"]),
    (["dev-clinic:sub-1", "dev-clinic:another"], ["dev-clinic:sub-1"]),
], ids=["other-provider", "two", "own-and-other", "not-a-link", "relinked-another",
        "accepted-and-another"])
def test_a_password_sign_in_holding_links_nobody_can_accept_is_unrecognised(
    client, identity, fake_hydra, clinic, links, accepted,
):
    """What the identity holds isn't the accepted link alone, and can't be
    accepted on first use: an admin resets it."""
    identity_id = _account(identity, "someone", institution=clinic, links=links, accepted=accepted)
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id))) == {
        "error": "sso_link_unrecognised",
    }
    assert identity.ended_login_sessions == ["sid-1"]
    assert _accepted("someone") == accepted


@pytest.mark.parametrize("accepted", [[], ["dev-clinic:sub-1"]], ids=["none", "one"])
def test_with_the_requirement_and_kratos_down_a_password_sign_in_fails_closed(
    client, identity, fake_hydra, clinic, accepted,
):
    identity_id = _account(
        identity, "someone", institution=clinic, links=["dev-clinic:sub-1"], accepted=accepted,
    )
    identity.fail.add("oidc_links")
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id))) == {
        "error": "identity_unavailable",
    }
    assert _refusals(identity_id) == ["identity_unavailable"]
    assert identity.ended_login_sessions == ["sid-1"]


def test_with_a_link_accepted_a_password_sign_in_is_still_sso_required(
    client, identity, fake_hydra, clinic,
):
    """An account that has signed in with its institution, and still holds
    that link: `sso_required`, and this browser's Kratos session ends."""
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:sub-1"], accepted=["dev-clinic:sub-1"],
    )
    this_browser = identity.sign_in_browser(identity_id)
    client.cookies.set(SESSION_COOKIE, this_browser, domain=TEST_COOKIE_DOMAIN)
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-this"}

    assert _refused(sign_in(client, fake_hydra, str(identity_id))) == {
        "error": "sso_required", "institution": "dev-clinic",
    }
    assert _refusals(identity_id) == ["sso_required"]
    assert identity.ended_login_sessions == ["sid-this"]
    assert this_browser not in identity.browser_sessions
    assert _calls(identity, "oidc_links") == [identity_id]


def _require_sso(institution: Institution) -> None:
    db = SessionLocal()
    try:
        db.get(Institution, institution.id).sso_required = True
        db.commit()
    finally:
        db.close()


def test_unlinking_in_account_security_doesnt_lock_them_out(
    client, identity, fake_hydra, open_clinic,
):
    """Linked and accepted, then unlinked in Account security (Kratos
    forgets the link, the app keeps the accepted one), then the requirement
    turned on. A password sign-in is sent to link, not told to use an
    institution sign-in that can't work; linking the same institution
    account again signs them in. Another one is for an admin."""
    links = ["dev-clinic:sub-1"]
    identity_id = _account(identity, "someone", institution=open_clinic, links=links)
    _sso(fake_hydra, sid="sid-1")
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == ["dev-clinic:sub-1"]

    identity.identities[identity_id].oidc_links.clear()  # unlinked in Account security
    _require_sso(open_clinic)
    client.cookies.clear()
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-2"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_link_needed"

    identity.identities[identity_id].oidc_links.append("dev-clinic:sub-1")  # the same, again
    client.cookies.clear()
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-3"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_required"
    client.cookies.clear()
    _sso(fake_hydra, sid="sid-4")
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == ["dev-clinic:sub-1"]
    assert len(_events(identity_id, "sso_link_accepted")) == 1

    # Another institution account in its place: an admin's reset.
    identity.identities[identity_id].oidc_links[:] = ["dev-clinic:sub-2"]
    for amr in (["password"], ["oidc"]):
        client.cookies.clear()
        fake_hydra.claims = {"amr": amr, "sid": "sid-5"}
        assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == (
            "sso_link_unrecognised"
        )
    assert _accepted("someone") == ["dev-clinic:sub-1"]


def test_linking_after_sso_link_needed_then_signing_in_with_the_institution(
    client, identity, fake_hydra, clinic,
):
    """The way through: refused with `sso_link_needed`, the person signs
    in to Kratos again and links in its settings flow; a password sign-in
    now is `sso_required`, not sent to link again; "Continue with
    <institution>" signs them in and accepts the link (first use)."""
    identity_id = _account(identity, "someone", institution=clinic)
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_link_needed"

    identity.identities[identity_id].oidc_links.append("dev-clinic:sub-1")  # linked in Kratos
    client.cookies.clear()
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-1b"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_required"
    client.cookies.clear()
    _sso(fake_hydra, sid="sid-2")
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == ["dev-clinic:sub-1"]
    assert len(_events(identity_id, "sso_link_accepted")) == 1

    # From then on, a password sign-in is plain `sso_required`.
    client.cookies.clear()
    fake_hydra.claims = {"amr": ["password"], "sid": "sid-3"}
    assert _refused(sign_in(client, fake_hydra, str(identity_id)))["error"] == "sso_required"


def test_without_the_requirement_nothing_is_sent_to_link(
    client, identity, fake_hydra, open_clinic,
):
    identity_id = _account(identity, "someone", institution=open_clinic)
    fake_hydra.claims = {"amr": ["password"]}
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _refusals(identity_id) == []


# ── GET /auth/kratos/institution (#263) ──────────────────────────────

INSTITUTION = "/auth/kratos/institution"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


def _kratos_session(client, identity, identity_id: uuid.UUID) -> str:
    """This browser holds a Kratos session for `identity_id`, and no other."""
    cookie = identity.sign_in_browser(identity_id)
    client.cookies.set(SESSION_COOKIE, cookie, domain=TEST_COOKIE_DOMAIN)
    return cookie


def test_a_kratos_session_learns_its_own_accounts_institution(client, identity, clinic):
    identity_id = _account(identity, "someone", institution=clinic)
    cookie = _kratos_session(client, identity, identity_id)

    r = client.get(INSTITUTION, headers=SAME_ORIGIN)

    assert r.status_code == 200, r.text
    assert r.json() == {"institution": {
        "name": "Dev Clinic", "slug": "dev-clinic", "providerIds": ["dev-clinic"],
        "ssoRequired": True,
    }}
    assert r.headers["cache-control"] == "no-store"
    # Whose it is comes from Kratos, by the cookie; no app session needed.
    assert _calls(identity, "session_identity") == [cookie]
    assert "session" not in client.cookies


def test_an_institution_that_doesnt_require_it_says_so(client, identity, open_clinic):
    _kratos_session(client, identity, _account(identity, "someone", institution=open_clinic))
    assert client.get(INSTITUTION, headers=SAME_ORIGIN).json()["institution"]["ssoRequired"] is False


def test_no_institution_is_null(client, identity, clinic):
    _kratos_session(client, identity, _account(identity, "someone"))
    r = client.get(INSTITUTION, headers=SAME_ORIGIN)
    assert r.status_code == 200, r.text
    assert r.json() == {"institution": None}


def test_the_sys_admin_has_none(client, identity, clinic):
    """Even one set behind the API's back (#261 refuses it)."""
    _kratos_session(client, identity, _account(identity, "ops", role="sys-admin", institution=clinic))
    assert client.get(INSTITUTION, headers=SAME_ORIGIN).json() == {"institution": None}


def test_an_identity_without_an_account_has_none(client, identity, clinic):
    _kratos_session(client, identity, identity.create("stray@clinic.example"))
    assert client.get(INSTITUTION, headers=SAME_ORIGIN).json() == {"institution": None}


@pytest.mark.parametrize("cookie", [None, "stale-or-forged"], ids=["no-cookie", "dead-cookie"])
def test_without_a_live_kratos_session_it_says_nothing(client, identity, clinic, cookie):
    _account(identity, "someone", institution=clinic)
    if cookie:
        client.cookies.set(SESSION_COOKIE, cookie, domain=TEST_COOKIE_DOMAIN)
    r = client.get(INSTITUTION, headers=SAME_ORIGIN)
    assert r.status_code == 401
    assert r.json()["detail"]["error"] == "no_kratos_session"
    assert _calls(identity, "session_identity") == ([cookie] if cookie else [])


def test_it_never_tells_another_accounts_institution(client, identity, clinic):
    """Only the Kratos session's own account: never one the request names,
    and not the app session's either."""
    elsewhere = _institution(
        "Other Clinic", domains=["other.example"], providers=["other-clinic"], sso_required=True,
    )
    mine = _account(identity, "mine", institution=clinic)
    theirs = _account(identity, "theirs", institution=elsewhere)
    signed_in_as(client, "theirs")  # their app session, in this browser
    _kratos_session(client, identity, mine)

    for params in ({}, {"username": "theirs"}, {"identity": str(theirs)}, {"slug": "other-clinic"}):
        r = client.get(INSTITUTION, params=params, headers=SAME_ORIGIN)
        assert r.json()["institution"]["name"] == "Dev Clinic", params

    # With only their app session, and no Kratos session: nothing.
    client.cookies.delete(SESSION_COOKIE, domain=TEST_COOKIE_DOMAIN)
    assert client.get(INSTITUTION, headers=SAME_ORIGIN).status_code == 401


def test_kratos_down_is_a_503(client, identity, clinic):
    _kratos_session(client, identity, _account(identity, "someone", institution=clinic))
    identity.fail.add("session_identity")
    r = client.get(INSTITUTION, headers=SAME_ORIGIN)
    assert r.status_code == 503
    assert r.json()["detail"]["error"] == "identity_unavailable"


def test_another_site_cant_ask(client, identity, clinic):
    _kratos_session(client, identity, _account(identity, "someone", institution=clinic))
    r = client.get(INSTITUTION, headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "csrf_failed"
    assert _calls(identity, "session_identity") == []


# ── POST …/reset-institution-sign-in ─────────────────────────────────


def _csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("csrf_token")}


def _seed(username: str, role: str) -> None:
    db = SessionLocal()
    try:
        db.add(Account(username=username, role=role, email=f"{username}@staff.example"))
        db.commit()
    finally:
        db.close()


def _seed_doctor(identity, username: str, institution: Institution, links: list[str]) -> int:
    identity_id = _account(
        identity, username, role="doctor", institution=institution,
        links=links, accepted=links[:1],
    )
    db = SessionLocal()
    try:
        doctor = Doctor(
            username=username, given_name="Test", family_name="Doctor",
            contact="+94 11 000 0000", email=f"{username}@clinic.example",
            slmc_registration_number=f"SLMC-{username}", qualifications="MBBS",
            practitioner_address="Test Address", institute_name="Test Clinic",
            rubber_stamp_key="test/stub-stamp-key.png", active=True,
            approved_at=datetime.now(timezone.utc),
        )
        db.add(doctor)
        db.commit()
        assert identity_id
        return doctor.doctor_id
    finally:
        db.close()


def test_an_admin_resets_an_accounts_institution_sign_in(client, identity, fake_hydra, clinic):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:owner", "dev-clinic:intruder"], accepted=["dev-clinic:owner"],
    )
    # A session that may have come through the intruder's link.
    theirs = signed_in_as(client, "someone")
    _seed("adm", "admin")
    signed_in_as(client, "adm")

    r = client.post("/accounts/someone/reset-institution-sign-in", headers=_csrf(client))

    assert r.status_code == 200, r.text
    assert r.json() == {"removedProviders": ["dev-clinic"]}
    assert identity.identities[identity_id].oidc_links == []
    assert _calls(identity, "remove_oidc_link") == [
        (identity_id, "dev-clinic:owner"), (identity_id, "dev-clinic:intruder"),
    ]
    assert _accepted("someone") == []
    [reset] = _events(identity_id, "sso_links_reset")
    assert reset.actor == "adm"
    assert reset.detail == {"removed": ["dev-clinic"], "accepted_forgotten": 1}
    # Every session ends: the app's, and Kratos's and Hydra's.
    [revoked] = _events(identity_id, "sessions_revoked")
    assert (revoked.reason, revoked.actor) == ("sso_links_reset", "adm")
    assert _calls(identity, "revoke_sessions") == [identity_id]
    use_cookies(client, theirs)
    assert client.get("/auth/me").status_code == 401

    # The next link they sign in with is accepted afresh.
    identity.identities[identity_id].oidc_links = ["dev-clinic:owner"]
    client.cookies.clear()
    _sso(fake_hydra)
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == ["dev-clinic:owner"]


@pytest.mark.parametrize("failing", ["oidc_links", "remove_oidc_link", "revoke_sessions"])
def test_a_reset_with_kratos_down_signs_them_out_and_forgets_nothing(
    client, identity, clinic, failing,
):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:owner"], accepted=["dev-clinic:owner"],
    )
    theirs = signed_in_as(client, "someone")
    identity.fail.add(failing)
    _seed("adm", "admin")
    signed_in_as(client, "adm")
    r = client.post("/accounts/someone/reset-institution-sign-in", headers=_csrf(client))
    assert (r.status_code, r.json()["detail"]["error"]) == (503, "identity_unavailable")
    # The app's sessions ended first; the accepted link is kept for the retry.
    assert _accepted("someone") == ["dev-clinic:owner"]
    assert _events(identity_id, "sso_links_reset") == []
    assert len(_events(identity_id, "sessions_revoked")) == 1
    use_cookies(client, theirs)
    assert client.get("/auth/me").status_code == 401

    # Retrying, with Kratos back, finishes it.
    identity.fail.clear()
    signed_in_as(client, "adm")
    r = client.post("/accounts/someone/reset-institution-sign-in", headers=_csrf(client))
    assert r.status_code == 200, r.text
    assert identity.identities[identity_id].oidc_links == []
    assert _accepted("someone") == []


def test_a_reset_of_an_account_with_nothing_linked(client, identity, clinic):
    _account(identity, "someone", institution=clinic)
    _seed("adm", "admin")
    signed_in_as(client, "adm")
    r = client.post("/accounts/someone/reset-institution-sign-in", headers=_csrf(client))
    assert r.status_code == 200, r.text
    assert r.json() == {"removedProviders": []}


@pytest.mark.parametrize("caller, target, status", [
    ("admin", "healthworker", 200),
    ("admin", "admin", 403),
    ("sys-admin", "admin", 200),
    ("healthworker", "healthworker", 403),
])
def test_who_may_reset(client, identity, clinic, caller, target, status):
    _account(identity, "target", role=target, institution=clinic, accepted=["dev-clinic:x"])
    _seed("caller", caller)
    signed_in_as(client, "caller")
    r = client.post("/accounts/target/reset-institution-sign-in", headers=_csrf(client))
    assert r.status_code == status, r.text
    assert _accepted("target") == ([] if status == 200 else ["dev-clinic:x"])


def test_a_doctors_institution_sign_in_is_reset_on_the_doctor(client, identity, clinic):
    doctor_id = _seed_doctor(identity, "dr_perera", clinic, ["dev-clinic:dr"])
    _seed("adm", "admin")
    signed_in_as(client, "adm")

    r = client.post(f"/doctors/{doctor_id}/reset-institution-sign-in", headers=_csrf(client))
    assert r.status_code == 200, r.text
    assert r.json() == {"removedProviders": ["dev-clinic"]}
    assert _accepted("dr_perera") == []

    r = client.post("/doctors/999999/reset-institution-sign-in", headers=_csrf(client))
    assert (r.status_code, r.json()["detail"]["error"]) == (404, "doctor_not_found")
    # A doctor's account isn't reset on /accounts.
    r = client.post("/accounts/dr_perera/reset-institution-sign-in", headers=_csrf(client))
    assert r.status_code == 403, r.text


# ── moving an account to another institution ─────────────────────────


@pytest.fixture
def other_clinic(clinic) -> Institution:
    """Other Clinic: provider `other-clinic`, without "SSO required"."""
    return _institution("Other Clinic", domains=["other.example"], providers=["other-clinic"])


def _session_version(username: str) -> int:
    db = SessionLocal()
    try:
        return db.get(Account, username).session_version
    finally:
        db.close()


def _institution_of(username: str) -> uuid.UUID | None:
    db = SessionLocal()
    try:
        return db.get(Account, username).institution_id
    finally:
        db.close()


def _identity_of(username: str) -> uuid.UUID:
    db = SessionLocal()
    try:
        return db.get(Account, username).kratos_identity_id
    finally:
        db.close()


def _move(client, username: str, institution: Institution | None, **more):
    _seed("adm", "admin")
    signed_in_as(client, "adm")
    return client.patch(
        f"/accounts/{username}", headers=_csrf(client),
        json={"institutionId": str(institution.id) if institution else None, **more},
    )


def test_moving_an_account_resets_its_institution_sign_in(
    client, identity, fake_hydra, open_clinic,
):
    """The old institution's link means nothing at the new one, and an
    accepted one kept would stop the new one ever being accepted."""
    other = _institution("Other Clinic", domains=["other.example"], providers=["other-clinic"])
    identity_id = _account(
        identity, "someone", institution=open_clinic,
        links=["dev-clinic:owner"], accepted=["dev-clinic:owner"],
    )
    before = _session_version("someone")

    r = _move(client, "someone", other)

    assert r.status_code == 200, r.text
    assert identity.identities[identity_id].oidc_links == []
    assert _accepted("someone") == []
    [reset] = _events(identity_id, "sso_links_reset")
    assert (reset.reason, reset.actor) == ("account_institution_changed", "adm")
    assert reset.detail == {"removed": ["dev-clinic"], "accepted_forgotten": 1}
    # Other Clinic doesn't require its sign-in: nobody is signed out.
    assert _session_version("someone") == before

    # The new institution's link is accepted on first use.
    identity.identities[identity_id].oidc_links = ["other-clinic:owner"]
    client.cookies.clear()
    _sso(fake_hydra)
    _signed_in(sign_in(client, fake_hydra, str(identity_id)), client, "someone")
    assert _accepted("someone") == ["other-clinic:owner"]


def test_clearing_an_accounts_institution_resets_it_too(client, identity, clinic):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:owner"], accepted=["dev-clinic:owner"],
    )
    before = _session_version("someone")
    r = _move(client, "someone", None)
    assert r.status_code == 200, r.text
    assert _institution_of("someone") is None
    assert identity.identities[identity_id].oidc_links == []
    assert _accepted("someone") == []
    assert _session_version("someone") == before


def test_an_unchanged_institution_resets_nothing(client, identity, clinic):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:owner"], accepted=["dev-clinic:owner"],
    )
    r = _move(client, "someone", clinic)
    assert r.status_code == 200, r.text
    assert _calls(identity, "oidc_links") == []
    assert identity.identities[identity_id].oidc_links == ["dev-clinic:owner"]
    assert _accepted("someone") == ["dev-clinic:owner"]


def test_a_move_with_nothing_linked_records_no_reset(client, identity, other_clinic):
    identity_id = _account(identity, "someone", institution=other_clinic)
    r = _move(client, "someone", None)
    assert r.status_code == 200, r.text
    assert _events(identity_id, "sso_links_reset") == []
    assert len(_events(identity_id, "account_institution_changed")) == 1


@pytest.mark.parametrize("failing", ["oidc_links", "remove_oidc_link"])
def test_with_kratos_down_the_move_fails_whole(client, identity, clinic, other_clinic, failing):
    identity_id = _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:owner"], accepted=["dev-clinic:owner"],
    )
    identity.fail.add(failing)
    r = _move(client, "someone", other_clinic, email="moved@other.example", fullName="Moved")

    assert (r.status_code, r.json()["detail"]["error"]) == (503, "identity_unavailable")
    assert _institution_of("someone") == clinic.id
    assert _accepted("someone") == ["dev-clinic:owner"]
    assert identity.identities[identity_id].oidc_links == ["dev-clinic:owner"]
    db = SessionLocal()
    try:
        account = db.get(Account, "someone")
        assert (account.email, account.full_name) == ("someone@clinic.example", None)
    finally:
        db.close()
    # Kratos's copy of the email went back too.
    assert identity.identities[identity_id].email == "someone@clinic.example"
    assert _events(identity_id, "sso_links_reset") == []
    assert _events(identity_id, "account_institution_changed") == []


@pytest.mark.parametrize("before, after, signed_out", [
    (None, "requires", True),
    ("open", "requires", True),
    ("requires", "also-requires", False),
    ("requires", "open", False),
    ("open", None, False),
])
def test_moving_into_an_institution_that_requires_its_sign_in_signs_them_out(
    client, identity, initialized_system, before, after, signed_out,
):
    """A password session from before mustn't outlast the requirement, as
    when an institution turns it on."""
    identity.oidc_providers = {"a", "b", "c"}
    places = {
        "open": _institution("Open", domains=["open.example"], providers=["a"]),
        "requires": _institution(
            "Requires", domains=["requires.example"], providers=["b"], sso_required=True,
        ),
        "also-requires": _institution(
            "Also Requires", domains=["also.example"], providers=["c"], sso_required=True,
        ),
    }
    identity_id = _account(identity, "someone", institution=places.get(before))
    theirs = signed_in_as(client, "someone")

    r = _move(client, "someone", places.get(after))

    assert r.status_code == 200, r.text
    revoked = _events(identity_id, "sessions_revoked")
    use_cookies(client, theirs)
    if signed_out:
        assert [(e.reason, e.actor) for e in revoked] == [("sso_required", "adm")]
        assert client.get("/auth/me").status_code == 401
    else:
        assert revoked == []
        assert client.get("/auth/me").status_code == 200


def test_moving_a_doctor_resets_their_institution_sign_in(client, identity, clinic, other_clinic):
    doctor_id = _seed_doctor(identity, "dr_perera", clinic, ["dev-clinic:dr"])
    identity_id = _identity_of("dr_perera")
    _seed("adm", "admin")
    signed_in_as(client, "adm")

    r = client.patch(
        f"/doctors/{doctor_id}", headers=_csrf(client),
        json={"institutionId": str(other_clinic.id)},
    )

    assert r.status_code == 200, r.text
    assert identity.identities[identity_id].oidc_links == []
    assert _accepted("dr_perera") == []
    [reset] = _events(identity_id, "sso_links_reset")
    assert reset.reason == "account_institution_changed"


def test_a_rejected_doctor_forgets_their_accepted_links(client, identity, clinic):
    doctor_id = _seed_doctor(identity, "dr_perera", clinic, ["dev-clinic:dr"])
    db = SessionLocal()
    try:
        db.get(Doctor, doctor_id).approved_at = None
        db.commit()
    finally:
        db.close()
    _seed("adm", "admin")
    signed_in_as(client, "adm")

    r = client.post(f"/doctors/{doctor_id}/reject", headers=_csrf(client), json={"reason": "x"})

    assert r.status_code == 200, r.text
    assert _accepted("dr_perera") == []
    assert _institution_of("dr_perera") is None
    # The identity is deleted, links and all: Kratos isn't asked to unlink.
    assert _calls(identity, "remove_oidc_link") == []
