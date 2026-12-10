"""Signing in with an institution, over HTTP (plan §9.3, §9.4, #264).

docker-compose.sso.yml runs navikt/mock-oauth2-server as Kratos's
`dev-clinic` provider. Each test gets an institution with it and a health
worker there (`clinic`, `clinic_worker`), and plays the person, their
institution's sign-in page and the sys-admin. Without the override these
tests skip (docs/E2E.md).
"""
from __future__ import annotations

import re

from institutions import in_app, link_and_accept
from people import signed_in
from stack import (
    APP,
    SSO_PROVIDER,
    address,
    audit,
    eventually,
    identities_holding,
    identity_id,
    oidc_links,
    query,
    unique,
)

UNLINKED = 4000001  # Kratos's message after an unlinked institution sign-in
REGISTRATION_DISABLED = re.compile("registration is not allowed", re.IGNORECASE)


def test_discovery_needs_only_the_domain(clinic, browsers):
    """The login page asks which institution an email's domain belongs to,
    sending only the domain (§9.4): an address is refused, so none reaches
    a URL or a log."""
    b = browsers()
    found = {"institution": {"name": clinic.name, "slug": clinic.slug}, "providerId": SSO_PROVIDER}
    r = b.api("GET", "/auth/sso/discover", params={"domain": clinic.domain})
    assert r.status_code == 200, r.text
    assert r.json() == found
    assert r.headers["cache-control"] == "no-store"
    assert b.api("GET", "/auth/sso/discover", params={"domain": clinic.domain.upper()}).json() == found
    # Exact domains only.
    for other in (f"staff.{clinic.domain}", f"other-{clinic.domain}"):
        r = b.api("GET", "/auth/sso/discover", params={"domain": other})
        assert r.json() == {"institution": None, "providerId": None}, other
    r = b.api("GET", "/auth/sso/discover", params={"domain": address("someone", clinic.domain)})
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "domain_invalid"
    r = b.api("GET", "/auth/sso/discover", params={"email": address("someone", clinic.domain)})
    assert r.status_code == 422
    # "Sign in with your institution" lists it.
    listed = b.api("GET", "/auth/sso/institutions").json()
    assert {"name": clinic.name, "slug": clinic.slug, "providerId": SSO_PROVIDER} in listed


def test_an_unlinked_institution_sign_in_creates_nothing(clinic, clinic_worker, browsers):
    """Registration is off, so Kratos sends an institution account nobody
    linked back to the login page with 4000001, and creates nothing (§9.3)."""
    b = browsers()
    # An email claim nobody has: a registration would succeed with it.
    subject, stranger = unique("stranger"), address("stranger", clinic.domain)
    landed = b.sso_sign_in(subject, email=stranger, login_hint=clinic_worker.email)
    # "Continue with" passes the typed email on to the institution's page.
    assert query(landed.idp)["login_hint"] == clinic_worker.email
    assert landed.url.startswith(f"{APP}/login?flow="), landed
    messages = b.login_messages(landed.url)
    assert [m for m, _ in messages] == [UNLINKED], messages
    assert REGISTRATION_DISABLED.search(messages[0][1]), messages
    # No identity for the subject or its email, and the account's own
    # identity didn't gain the link.
    assert identities_holding(f"{SSO_PROVIDER}:{subject}") == []
    assert identities_holding(stranger) == []
    assert oidc_links(identity_id(clinic_worker.email)) == []
    assert not b.kratos_session_alive()
    assert b.me().status_code == 401


def test_link_then_sign_in_with_the_institution(clinic_worker, browsers):
    """Linked from Account security with a password session, the
    institution account signs in through Hydra, `amr` `oidc`, and its first
    sign-in makes the link the account's own (§9.3)."""
    person = clinic_worker
    subject = unique("someone")
    owner = signed_in(browsers, person)
    linked = owner.link(subject, email=person.email)
    assert linked["state"] == "success"
    assert linked.get("active") == "oidc"
    identity = identity_id(person.email)
    assert oidc_links(identity) == [f"{SSO_PROVIDER}:{subject}"]
    # Kratos's admin lookup finds an identity by its institution link too, so
    # the unlinked test's "nobody holds the subject" means something.
    assert [i["id"] for i in identities_holding(f"{SSO_PROVIDER}:{subject}")] == [identity]

    b = browsers()
    landed = b.sso_sign_in(subject, email=person.email, login_hint=person.email,
                           next_path="/healthworker/patients")
    assert landed.url == f"{APP}/healthworker/patients", landed
    assert b.me().json() == {"username": person.username, "role": "healthworker"}
    assert b.id_token()["amr"] == ["oidc"]
    trail = audit(person.username)
    assert trail.sso_links == [f"{SSO_PROVIDER}:{subject}"]
    assert len(trail.of("sso_link_accepted")) == 1
    assert trail.of("signed_in")[-1]["detail"] == {"amr": ["oidc"]}

    # Accepted once: another institution sign-in records nothing more.
    again = browsers().sso_sign_in(subject, email=person.email)
    assert in_app(again.url), again
    assert len(audit(person.username).of("sso_link_accepted")) == 1


def test_requiring_the_institution_refuses_the_password(clinic, clinic_worker, sysadmin,
                                                        browsers):
    """Turning `sso_required` on signs the institution's accounts out; a
    password then ends on the refusal, this browser's sessions ended, and
    the institution still signs in (§9.3)."""
    person = clinic_worker
    subject = link_and_accept(browsers, person)
    elsewhere = signed_in(browsers, person)
    assert elsewhere.me().status_code == 200

    clinic.require_sso()
    me = elsewhere.me()
    assert me.status_code == 401
    assert me.json()["detail"]["error"] == "session_revoked"

    b = browsers()
    refused = b.sign_in(person.email, person.password)
    assert refused.error == "sso_required", refused
    assert query(refused.url)["institution"] == clinic.slug
    assert b.me().status_code == 401
    assert eventually(lambda: not b.kratos_session_alive(), timeout=5)

    c = browsers()
    landed = c.sso_sign_in(subject, email=person.email)
    assert in_app(landed.url), landed
    assert c.me().status_code == 200
    assert c.id_token()["amr"] == ["oidc"]

    trail = audit(person.username)
    revoked = trail.of("sessions_revoked")[-1]
    assert (revoked["reason"], revoked["actor"]) == ("sso_required", sysadmin.username)
    assert [e["reason"] for e in trail.of("sign_in_refused")] == ["sso_required"]


def test_a_link_swapped_with_the_password_is_refused(clinic, clinic_worker, browsers):
    """Kratos still takes the password of an account whose institution
    requires its sign-in, and that session can change its links. Someone
    with the password swaps the owner's institution account for their own;
    the app accepted the owner's, so theirs is refused (§9.3)."""
    person = clinic_worker
    owner_subject = link_and_accept(browsers, person)
    clinic.require_sso()

    intruder = browsers()
    intruder.kratos_sign_in(person.email, person.password)
    # Kratos won't link a second institution account beside the first.
    assert intruder.unlink()["state"] == "success"
    intruder_subject = unique("intruder")
    assert intruder.link(intruder_subject, email=person.email)["state"] == "success"
    assert oidc_links(identity_id(person.email)) == [f"{SSO_PROVIDER}:{intruder_subject}"]

    b = browsers()
    refused = b.sso_sign_in(intruder_subject, email=person.email)
    assert refused.error == "sso_link_unrecognised", refused
    assert "institution" not in query(refused.url)
    assert b.me().status_code == 401
    trail = audit(person.username)
    assert trail.sso_links == [f"{SSO_PROVIDER}:{owner_subject}"]
    assert trail.of("sign_in_refused")[-1]["reason"] == "sso_link_unrecognised"


def test_resetting_institution_sign_in(clinic, clinic_worker, browsers):
    """The admin's "Reset institution sign-in" unlinks the account and
    ends its sessions; under `sso_required` its password is then sent to
    link again (`sso_link_needed`), leaving nothing signed in, and the next
    link it signs in with is accepted afresh (§9.3)."""
    person = clinic_worker
    subject = link_and_accept(browsers, person)
    clinic.require_sso()
    owner = browsers()
    assert in_app(owner.sso_sign_in(subject, email=person.email).url)
    assert owner.me().status_code == 200
    assert owner.kratos_session_alive()

    r = clinic.ops.api("POST", f"/accounts/{person.username}/reset-institution-sign-in")
    assert r.status_code == 200, r.text
    assert r.json() == {"removedProviders": [SSO_PROVIDER]}
    assert oidc_links(identity_id(person.email)) == []
    assert owner.me().status_code == 401
    assert eventually(lambda: not owner.kratos_session_alive(), timeout=5)
    trail = audit(person.username)
    assert trail.sso_links == []
    reset = trail.of("sso_links_reset")[-1]
    assert reset["detail"] == {"removed": [SSO_PROVIDER], "accepted_forgotten": 1}
    assert trail.of("sessions_revoked")[-1]["reason"] == "sso_links_reset"

    b = browsers()
    refused = b.sign_in(person.email, person.password, next_path="/healthworker/patients")
    assert refused.error == "sso_link_needed", refused
    assert query(refused.url)["institution"] == clinic.slug
    assert query(refused.url)["next"] == "/healthworker/patients"
    assert b.me().status_code == 401
    assert eventually(lambda: not b.kratos_session_alive(), timeout=5)

    # "Link your account": Kratos's own sign-in, back to Account security.
    b.kratos_sign_in(person.email, person.password,
                     return_to=f"{APP}/settings?link={clinic.slug}&next=/healthworker/patients")
    new_subject = unique("someone")
    assert b.link(new_subject, email=person.email)["state"] == "success"
    landed = browsers().sso_sign_in(new_subject, email=person.email)
    assert in_app(landed.url), landed
    trail = audit(person.username)
    assert trail.sso_links == [f"{SSO_PROVIDER}:{new_subject}"]
    assert len(trail.of("sso_link_accepted")) == 2
