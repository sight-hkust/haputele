"""The institutions registry, /institutions (#261, plan §9.4).

The rules (services/institutions.py): names unique ignoring case, slugs
url-safe and unique, email domains validated, lowercased and each one
institution's at most, provider IDs in Kratos's shape and each one
institution's at most (D20), "SSO required" only with a provider, and no
deleting an institution that accounts belong to. Then who may do what: the
sys-admin everything, admins list only, everyone else nothing. And each
provider ID's status, read from the fake Kratos's login flow: configured,
not configured, or unknown when Kratos doesn't answer.

Accounts and their institution are in test_account_institutions.py.
"""
import uuid

import pytest
from fastapi import HTTPException

from app.database import SessionLocal
from app.models import Account, AuthEvent, Institution
from app.services import institutions as institutions_service
from tests.cookies import sign_in, use_cookies
from tests.setup_support import sysadmin_signed_in


def _csrf(client) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token, "csrf_token cookie not set"
    return {"X-CSRF-Token": token}


def _code(resp) -> str:
    return resp.json()["detail"]["error"]


def _create(client, **body):
    body.setdefault("name", "Clinic A")
    return client.post("/institutions", json=body, headers=_csrf(client))


def _created(client, **body) -> dict:
    r = _create(client, **body)
    assert r.status_code == 201, r.text
    return r.json()


def _patch(client, institution_id, **body):
    return client.patch(f"/institutions/{institution_id}", json=body, headers=_csrf(client))


def _delete(client, institution_id):
    return client.delete(f"/institutions/{institution_id}", headers=_csrf(client))


def _add_account(username: str, role: str, institution_id: str | None = None) -> None:
    db = SessionLocal()
    try:
        db.add(Account(
            username=username, role=role,
            institution_id=uuid.UUID(institution_id) if institution_id else None,
        ))
        db.commit()
    finally:
        db.close()


def _set_institution(username: str, institution_id: str | None) -> None:
    db = SessionLocal()
    try:
        db.get(Account, username).institution_id = (
            uuid.UUID(institution_id) if institution_id else None
        )
        db.commit()
    finally:
        db.close()


@pytest.fixture
def sysadmin(client, seeded_setup_token):
    """The client, signed in as the sys-admin, `ops`."""
    sysadmin_signed_in(client, seeded_setup_token)
    return client


# ── the rules ────────────────────────────────────────────────────────


def test_create_cleans_the_fields_and_derives_the_slug(sysadmin):
    body = _created(
        sysadmin,
        name="  Lanka   General Hospital ",
        emailDomains=["@LGH.lk", "lgh.lk", " Staff.LGH.LK "],
        kratosProviderIds=["lgh-entra", "lgh-entra"],
    )
    assert body["name"] == "Lanka General Hospital"
    assert body["slug"] == "lanka-general-hospital"
    assert body["emailDomains"] == ["lgh.lk", "staff.lgh.lk"]
    assert [p["id"] for p in body["kratosProviders"]] == ["lgh-entra"]
    assert body["ssoRequired"] is False
    assert body["accountCount"] == 0
    assert uuid.UUID(body["id"])

    listed = sysadmin.get("/institutions").json()
    assert [i["id"] for i in listed] == [body["id"]]


def test_slugs_are_url_safe_and_unique(sysadmin):
    first = _created(sysadmin, name="Clinic A")
    assert first["slug"] == "clinic-a"
    # Another name with the same slug gets the next free one.
    assert _created(sysadmin, name="Clinic-A!")["slug"] == "clinic-a-2"
    # Accents go; a name with nothing usable still gets one.
    assert _created(sysadmin, name="Clínica Médica")["slug"] == "clinica-medica"
    assert _created(sysadmin, name="කොළඹ")["slug"] == "institution"

    # A slug given is kept, lowercased, but must be free and url-safe.
    assert _created(sysadmin, name="Clinic B", slug="Cb")["slug"] == "cb"
    r = _create(sysadmin, name="Clinic C", slug="cb")
    assert (r.status_code, _code(r)) == (422, "institution_slug_taken")
    for bad in ("not a slug", "-cb", "cb-", "c_b", "x" * 65):
        r = _create(sysadmin, name="Clinic C", slug=bad)
        assert (r.status_code, _code(r)) == (422, "institution_slug_invalid"), bad

    # Renaming keeps the slug; a null slug derives it from the name again.
    r = _patch(sysadmin, first["id"], name="Clinic Alpha")
    assert r.json()["slug"] == "clinic-a"
    r = _patch(sysadmin, first["id"], slug=None)
    assert r.json()["slug"] == "clinic-alpha"


def test_names_are_required_and_unique_ignoring_case(sysadmin):
    a = _created(sysadmin, name="Clinic A")
    b = _created(sysadmin, name="Clinic B")

    for blank in ("", "   "):
        r = _create(sysadmin, name=blank)
        assert (r.status_code, _code(r)) == (422, "institution_name_required")
    r = _create(sysadmin, name="x" * 201)
    assert (r.status_code, _code(r)) == (422, "institution_name_too_long")
    r = _create(sysadmin, name="clinic a")
    assert (r.status_code, _code(r)) == (422, "institution_name_taken")
    r = _patch(sysadmin, b["id"], name="CLINIC A")
    assert (r.status_code, _code(r)) == (422, "institution_name_taken")
    r = _patch(sysadmin, b["id"], name=None)
    assert (r.status_code, _code(r)) == (422, "institution_name_required")
    # Its own name, in other capitals, is no clash.
    r = _patch(sysadmin, a["id"], name="CLINIC A")
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "CLINIC A"


@pytest.mark.parametrize("domain", [
    "not a domain", "x@clinic.lk", "clinic", "clinic..lk", "clinic.lk.",
    # The placeholder domain (D24), like any .local one.
    "haputele.local", "", "a" * 250 + ".lk",
])
def test_invalid_email_domains_are_refused(sysadmin, domain):
    r = _create(sysadmin, emailDomains=["clinic.lk", domain])
    assert (r.status_code, _code(r)) == (422, "institution_domain_invalid")
    assert r.json()["detail"]["domain"] == domain.strip()


def test_an_email_domain_belongs_to_one_institution(sysadmin):
    a = _created(sysadmin, name="Clinic A", emailDomains=["clinic.lk"])
    b = _created(sysadmin, name="Clinic B", emailDomains=["other.lk"])

    r = _create(sysadmin, name="Clinic C", emailDomains=["third.lk", "CLINIC.LK"])
    assert (r.status_code, _code(r)) == (422, "institution_domain_taken")
    assert r.json()["detail"]["domain"] == "clinic.lk"
    assert r.json()["detail"]["institution"] == "Clinic A"
    r = _patch(sysadmin, b["id"], emailDomains=["other.lk", "clinic.lk"])
    assert (r.status_code, _code(r)) == (422, "institution_domain_taken")

    # An institution's own domains are no clash with itself.
    r = _patch(sysadmin, a["id"], emailDomains=["clinic.lk", "mail.clinic.lk"])
    assert r.status_code == 200, r.text
    # Once given up, a domain is free for another.
    assert _patch(sysadmin, a["id"], emailDomains=[]).json()["emailDomains"] == []
    r = _patch(sysadmin, b["id"], emailDomains=["other.lk", "clinic.lk"])
    assert r.json()["emailDomains"] == ["other.lk", "clinic.lk"]


# The deployment's kratos.yml template's rule (#264): `^[a-z0-9]+(-[a-z0-9]+)*$`.
@pytest.mark.parametrize("provider", [
    "Clinic-A", "clinic a", "clinic/a", "clinic.a", "clinic_a", "-clinic", "clinic-",
    "clinic--a", "", "x" * 65,
])
def test_provider_ids_must_have_kratos_shape(sysadmin, provider):
    r = _create(sysadmin, kratosProviderIds=[provider])
    assert (r.status_code, _code(r)) == (422, "institution_provider_invalid")


def test_provider_ids_of_kratos_shape_are_accepted(sysadmin):
    body = _created(sysadmin, kratosProviderIds=["clinic-a", "clinic-a2", "9lives"])
    assert [p["id"] for p in body["kratosProviders"]] == ["clinic-a", "clinic-a2", "9lives"]


def test_a_provider_belongs_to_one_institution(sysadmin):
    """D20: with "SSO required", a sign-in through another institution's
    provider mustn't count as the institution's own."""
    a = _created(sysadmin, name="Clinic A", kratosProviderIds=["clinic-a"])
    b = _created(sysadmin, name="Clinic B")

    r = _create(sysadmin, name="Clinic C", kratosProviderIds=["clinic-a"])
    assert (r.status_code, _code(r)) == (422, "institution_provider_taken")
    assert (r.json()["detail"]["provider"], r.json()["detail"]["institution"]) == (
        "clinic-a", "Clinic A",
    )
    r = _patch(sysadmin, b["id"], kratosProviderIds=["clinic-a"])
    assert (r.status_code, _code(r)) == (422, "institution_provider_taken")
    r = _patch(sysadmin, a["id"], kratosProviderIds=["clinic-a", "clinic-a-new"])
    assert r.status_code == 200, r.text


def test_sso_required_needs_a_provider(sysadmin):
    r = _create(sysadmin, ssoRequired=True)
    assert (r.status_code, _code(r)) == (422, "institution_sso_needs_provider")

    body = _created(sysadmin, ssoRequired=True, kratosProviderIds=["clinic-a"])
    assert body["ssoRequired"] is True
    # Taking the last provider away while it's required is refused...
    r = _patch(sysadmin, body["id"], kratosProviderIds=[])
    assert (r.status_code, _code(r)) == (422, "institution_sso_needs_provider")
    r = _patch(sysadmin, body["id"], kratosProviderIds=None)
    assert (r.status_code, _code(r)) == (422, "institution_sso_needs_provider")
    # ...unless it stops being required in the same change.
    r = _patch(sysadmin, body["id"], kratosProviderIds=[], ssoRequired=False)
    assert r.status_code == 200, r.text
    assert (r.json()["ssoRequired"], r.json()["kratosProviders"]) == (False, [])
    r = _patch(sysadmin, body["id"], ssoRequired=True)
    assert (r.status_code, _code(r)) == (422, "institution_sso_needs_provider")


def test_requiring_sso_signs_everyone_at_the_institution_out(sysadmin):
    """Sessions minted by a password sign-in mustn't outlast the
    requirement (#262): turning it on ends every session of the
    institution's accounts, so each signs in again through it."""
    body = _created(sysadmin, kratosProviderIds=["clinic-a"])
    other = _created(sysadmin, name="Clinic B", kratosProviderIds=["clinic-b"])
    _add_account("nimal", "healthworker", body["id"])
    _add_account("sena", "admin", body["id"])
    _add_account("kamal", "healthworker", other["id"])
    _add_account("ravi", "healthworker")
    sessions = {u: sign_in(sysadmin, u) for u in ("nimal", "sena", "kamal", "ravi")}
    # The API never gives the sys-admin an institution; even with one set
    # behind its back, it isn't signed out.
    _set_institution("ops", body["id"])
    sessions["ops"] = sign_in(sysadmin, "ops")

    def me(username: str) -> int:
        use_cookies(sysadmin, sessions[username])
        return sysadmin.get("/auth/me").status_code

    use_cookies(sysadmin, sessions["ops"])
    assert _patch(sysadmin, body["id"], ssoRequired=True).status_code == 200
    assert {u: me(u) for u in sessions} == {
        "nimal": 401, "sena": 401, "kamal": 200, "ravi": 200, "ops": 200,
    }

    # Already required, or no longer: nobody else is signed out.
    sessions["nimal"] = sign_in(sysadmin, "nimal")
    use_cookies(sysadmin, sessions["ops"])
    assert _patch(sysadmin, body["id"], name="Clinic Alpha", ssoRequired=True).status_code == 200
    assert _patch(sysadmin, body["id"], ssoRequired=False).status_code == 200
    assert me("nimal") == 200

    db = SessionLocal()
    try:
        revoked = db.query(AuthEvent).filter(
            AuthEvent.event == "sessions_revoked", AuthEvent.reason == "sso_required",
            AuthEvent.username.in_(["nimal", "sena", "kamal", "ravi", "ops"]),
        ).all()
        assert sorted((e.username, e.actor) for e in revoked) == [
            ("nimal", "ops"), ("sena", "ops"),
        ]
    finally:
        db.close()


def test_an_omitted_field_is_left_as_it_is(sysadmin):
    body = _created(
        sysadmin, emailDomains=["clinic.lk"], kratosProviderIds=["clinic-a"], ssoRequired=True,
    )
    r = _patch(sysadmin, body["id"], name="Clinic Alpha")
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["emailDomains"] == ["clinic.lk"]
    assert [p["id"] for p in after["kratosProviders"]] == ["clinic-a"]
    assert after["ssoRequired"] is True
    assert after["updatedAt"] > body["updatedAt"]


def test_an_institution_with_accounts_cant_be_deleted(sysadmin):
    body = _created(sysadmin)
    _add_account("nimal", "healthworker", body["id"])
    _add_account("sena", "admin", body["id"])
    assert sysadmin.get("/institutions").json()[0]["accountCount"] == 2

    r = _delete(sysadmin, body["id"])
    assert (r.status_code, _code(r)) == (409, "institution_in_use")
    assert r.json()["detail"]["accounts"] == 2

    _set_institution("nimal", None)
    _set_institution("sena", None)
    assert _delete(sysadmin, body["id"]).status_code == 204
    assert sysadmin.get("/institutions").json() == []
    # The accounts stay.
    db = SessionLocal()
    try:
        assert db.get(Account, "nimal") is not None
    finally:
        db.close()


def test_an_unknown_institution_is_404(sysadmin):
    missing = uuid.uuid4()
    r = _patch(sysadmin, missing, name="X")
    assert (r.status_code, _code(r)) == (404, "institution_not_found")
    r = _delete(sysadmin, missing)
    assert (r.status_code, _code(r)) == (404, "institution_not_found")


@pytest.mark.parametrize("write", ["update", "delete"])
def test_one_deleted_by_another_request_meanwhile_is_404(sysadmin, write):
    """The edit reads the institution again under the lock: one another
    request deleted since this one loaded it is gone, not a 500."""
    body = _created(sysadmin)
    institution_id = uuid.UUID(body["id"])
    db = SessionLocal()
    try:
        # Loaded, as a request that hasn't taken the lock yet holds it.
        assert db.get(Institution, institution_id) is not None
        other = SessionLocal()
        try:
            institutions_service.delete(other, institution_id, actor="ops")
        finally:
            other.close()
        with pytest.raises(HTTPException) as caught:
            if write == "update":
                institutions_service.update(db, institution_id, {"name": "X"}, actor="ops")
            else:
                institutions_service.delete(db, institution_id, actor="ops")
        assert caught.value.status_code == 404
        assert caught.value.detail["error"] == "institution_not_found"
    finally:
        db.rollback()
        db.close()


def test_changes_are_recorded_in_the_auth_trail(sysadmin):
    body = _created(sysadmin, name="Clinic A", emailDomains=["clinic.lk"])
    _patch(sysadmin, body["id"], kratosProviderIds=["clinic-a"], ssoRequired=True)
    # A change that changes nothing records nothing.
    _patch(sysadmin, body["id"], name="Clinic A")
    _patch(sysadmin, body["id"], ssoRequired=False)
    _delete(sysadmin, body["id"])

    db = SessionLocal()
    try:
        # The trail isn't wiped between tests: this institution's events.
        events = (
            db.query(AuthEvent)
            .filter(AuthEvent.detail["institution_id"].astext == body["id"])
            .order_by(AuthEvent.id)
            .all()
        )
    finally:
        db.close()
    assert [e.event for e in events] == [
        "institution_created", "institution_updated", "institution_updated", "institution_deleted",
    ]
    assert {e.actor for e in events} == {"ops"}
    assert {e.username for e in events} == {None}
    assert events[0].detail["email_domains"] == ["clinic.lk"]
    assert events[1].detail["changes"] == {
        "kratos_provider_ids": {"from": [], "to": ["clinic-a"]},
        "sso_required": {"from": False, "to": True},
    }
    assert events[2].detail["changes"] == {"sso_required": {"from": True, "to": False}}
    assert events[3].detail["institution_id"] == body["id"]


# ── who may do what ──────────────────────────────────────────────────


def test_admins_list_institutions_but_cant_change_them(sysadmin):
    body = _created(sysadmin, emailDomains=["clinic.lk"], kratosProviderIds=["clinic-a"])
    _add_account("some_admin", "admin")
    sign_in(sysadmin, "some_admin")

    r = sysadmin.get("/institutions")
    assert r.status_code == 200, r.text
    assert [(i["id"], i["name"], i["emailDomains"]) for i in r.json()] == [
        (body["id"], "Clinic A", ["clinic.lk"]),
    ]
    for r in (
        _create(sysadmin, name="Clinic B"),
        _patch(sysadmin, body["id"], name="Clinic B"),
        _delete(sysadmin, body["id"]),
    ):
        assert (r.status_code, _code(r)) == (403, "forbidden")


@pytest.mark.parametrize("role", ["healthworker", "doctor"])
def test_healthworkers_and_doctors_get_403(sysadmin, role):
    body = _created(sysadmin)
    _add_account("someone", role)
    sign_in(sysadmin, "someone")

    for r in (
        sysadmin.get("/institutions"),
        _create(sysadmin, name="Clinic B"),
        _patch(sysadmin, body["id"], name="Clinic B"),
        _delete(sysadmin, body["id"]),
    ):
        assert (r.status_code, _code(r)) == (403, "forbidden")


def test_signed_out_gets_401(client, initialized_system):
    assert client.get("/institutions").status_code == 401


# ── Kratos's providers ───────────────────────────────────────────────


def test_each_provider_says_whether_kratos_has_it(sysadmin, identity):
    identity.oidc_providers = {"clinic-a", "someone-else"}
    body = _created(sysadmin, kratosProviderIds=["clinic-a", "clinic-a-typo"])
    assert body["kratosProviders"] == [
        {"id": "clinic-a", "status": "configured"},
        {"id": "clinic-a-typo", "status": "not_configured"},
    ]
    assert sysadmin.get("/institutions").json()[0]["kratosProviders"] == body["kratosProviders"]


def test_with_the_oidc_method_off_nothing_is_configured(sysadmin, identity):
    identity.oidc_providers = set()
    body = _created(sysadmin, kratosProviderIds=["clinic-a"])
    assert body["kratosProviders"] == [{"id": "clinic-a", "status": "not_configured"}]


def test_kratos_down_makes_the_status_unknown_not_an_error(sysadmin, identity):
    identity.oidc_providers = {"clinic-a"}
    identity.fail.add("configured_oidc_providers")
    r = _create(sysadmin, kratosProviderIds=["clinic-a"])
    assert r.status_code == 201, r.text
    assert r.json()["kratosProviders"] == [{"id": "clinic-a", "status": "unknown"}]
    r = sysadmin.get("/institutions")
    assert r.status_code == 200, r.text
    assert r.json()[0]["kratosProviders"] == [{"id": "clinic-a", "status": "unknown"}]


def _asked(identity) -> int:
    return sum(1 for method, _ in identity.calls if method == "configured_oidc_providers")


def test_kratos_is_asked_once_in_a_while(sysadmin, identity):
    identity.oidc_providers = {"clinic-a"}
    _created(sysadmin, kratosProviderIds=["clinic-a", "clinic-b"])
    for _ in range(3):
        sysadmin.get("/institutions")
    assert _asked(identity) == 1

    # Within the cache, a provider added to Kratos shows only once it lapses.
    identity.oidc_providers = {"clinic-a", "clinic-b"}
    assert sysadmin.get("/institutions").json()[0]["kratosProviders"][1]["status"] == "not_configured"
    institutions_service.clear_provider_cache()
    assert sysadmin.get("/institutions").json()[0]["kratosProviders"][1]["status"] == "configured"
    assert _asked(identity) == 2


def test_a_kratos_that_didnt_answer_is_asked_again_sooner(sysadmin, identity, monkeypatch):
    monkeypatch.setattr(institutions_service, "PROVIDER_STATUS_RETRY_SECONDS", 0.0)
    identity.fail.add("configured_oidc_providers")
    _created(sysadmin, kratosProviderIds=["clinic-a"])
    identity.fail.clear()
    identity.oidc_providers = {"clinic-a"}
    r = sysadmin.get("/institutions")
    assert r.json()[0]["kratosProviders"] == [{"id": "clinic-a", "status": "configured"}]
    assert _asked(identity) == 2


def test_kratos_isnt_asked_when_no_institution_has_a_provider(sysadmin, identity):
    _created(sysadmin, emailDomains=["clinic.lk"])
    assert sysadmin.get("/institutions").status_code == 200
    assert _asked(identity) == 0
