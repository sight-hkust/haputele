"""An account's institution (#261, plan §9.4).

When an account is created without one named, it gets the institution
whose email domains include its email's, if any: operating accounts
(POST /accounts) and doctors alike, since every path goes through
`services.accounts.add_account`. Whoever manages the account may set or
clear it, on create and on PATCH (a doctor's on PATCH /doctors/{id}), and
the roster shows it. Changing it is recorded in the auth trail. Rejecting
a doctor clears theirs; the sys-admin never has one.

The registry itself is in test_institutions.py.
"""
import base64
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.database import SessionLocal
from app.models import Account, AuthEvent, Doctor, Institution
from app.services import accounts as accounts_service
from app.services import doctor_invites, institutions
from tests.cookies import sign_in
from tests.setup_support import sysadmin_signed_in


_PNG_1x1 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff"
    b"\xff?\x00\x05\xfe\x02\xfe\x9a\x9c\xa9\x83\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


def _csrf(client) -> dict[str, str]:
    token = client.cookies.get("csrf_token")
    assert token, "csrf_token cookie not set"
    return {"X-CSRF-Token": token}


def _code(resp) -> str:
    return resp.json()["detail"]["error"]


def _institution(client, name, domains=()) -> dict:
    r = client.post(
        "/institutions", json={"name": name, "emailDomains": list(domains)}, headers=_csrf(client),
    )
    assert r.status_code == 201, r.text
    return {"id": r.json()["id"], "name": name}


def _create_account(client, email, role="healthworker", **extra):
    return client.post(
        "/accounts", json={"email": email, "role": role, **extra}, headers=_csrf(client),
    )


def _roster_row(client, username) -> dict:
    return next(a for a in client.get("/accounts").json() if a["username"] == username)


def _institution_id_of(username) -> uuid.UUID | None:
    db = SessionLocal()
    try:
        return db.get(Account, username).institution_id
    finally:
        db.close()


@pytest.fixture
def sysadmin(client, seeded_setup_token):
    """The client, signed in as the sys-admin, with two institutions."""
    sysadmin_signed_in(client, seeded_setup_token)
    client.lgh = _institution(client, "Lanka General", ["lgh.lk", "staff.lgh.lk"])
    client.kandy = _institution(client, "Kandy Clinic", ["kandyclinic.lk"])
    return client


# ── the default from the email ───────────────────────────────────────


def test_a_new_account_gets_its_email_domains_institution(sysadmin):
    r = _create_account(sysadmin, "Nimal@LGH.lk")
    assert r.status_code == 201, r.text
    assert r.json()["institution"] == sysadmin.lgh
    assert _roster_row(sysadmin, "nimal")["institution"] == sysadmin.lgh

    r = _create_account(sysadmin, "sena@staff.lgh.lk", role="admin")
    assert r.json()["institution"] == sysadmin.lgh


@pytest.mark.parametrize("email", [
    "kamal@gmail.com",
    # Exact domains only: a subdomain isn't covered.
    "kamal@mail.lgh.lk",
    "kamal@haputele.local",
])
def test_an_email_at_no_institutions_domain_gets_none(sysadmin, email):
    r = _create_account(sysadmin, email)
    assert r.status_code == 201, r.text
    assert r.json()["institution"] is None
    assert _roster_row(sysadmin, "kamal")["institution"] is None


def test_the_creator_can_pick_another_institution_or_none(sysadmin):
    r = _create_account(sysadmin, "nimal@lgh.lk", institutionId=sysadmin.kandy["id"])
    assert r.status_code == 201, r.text
    assert r.json()["institution"] == sysadmin.kandy

    r = _create_account(sysadmin, "sena@lgh.lk", institutionId=None)
    assert r.status_code == 201, r.text
    assert r.json()["institution"] is None
    assert _institution_id_of("sena") is None


def test_an_unknown_institution_creates_nothing(sysadmin, identity):
    r = _create_account(sysadmin, "nimal@lgh.lk", institutionId=str(uuid.uuid4()))
    assert (r.status_code, _code(r)) == (422, "institution_not_found")
    assert identity.by_email("nimal@lgh.lk") is None
    db = SessionLocal()
    try:
        assert db.query(Account).filter_by(email="nimal@lgh.lk").first() is None
    finally:
        db.close()


def test_doctors_get_their_email_domains_institution_too(sysadmin):
    """Doctors are created by the legacy form and by onboarding, neither of
    which names an institution: both take the default."""
    r = sysadmin.post("/doctors", json={
        "givenName": "Asha", "familyName": "Silva", "contact": "+94 11 555 0100",
        "email": "asha@lgh.lk", "slmcRegistrationNumber": "SLMC-123",
        "qualifications": "MBBS", "practitionerAddress": "1 Test St",
        "instituteName": "Lanka General", "rubberStampImage": _PNG_1x1,
    }, headers=_csrf(sysadmin))
    assert r.status_code == 201, r.text
    assert str(_institution_id_of(r.json()["username"])) == sysadmin.lgh["id"]

    db = SessionLocal()
    try:
        _, raw = doctor_invites.issue_new_doctor(db, email="ravi@kandyclinic.lk", family_name=None)
    finally:
        db.close()
    r = sysadmin.post(f"/doctor-onboarding/{raw}", json={
        "givenName": "Ravi", "familyName": "Perera", "contact": "+94 11 555 0102",
        "slmcRegistrationNumber": "SLMC-456", "qualifications": "MBBS",
        "practitionerAddress": "2 Test St", "instituteName": "Kandy Clinic",
        "rubberStampImage": _PNG_1x1,
    })
    assert r.status_code == 200, r.text
    assert str(_institution_id_of("ravi")) == sysadmin.kandy["id"]
    # The sys-admin's roster shows doctors' institutions as well.
    assert _roster_row(sysadmin, "ravi")["institution"] == sysadmin.kandy


# ── changing it ──────────────────────────────────────────────────────


def _patch(client, username, **body):
    return client.patch(f"/accounts/{username}", json=body, headers=_csrf(client))


def test_whoever_manages_the_account_can_set_and_clear_it(sysadmin):
    _create_account(sysadmin, "nimal@gmail.com")

    r = _patch(sysadmin, "nimal", institutionId=sysadmin.lgh["id"])
    assert r.status_code == 200, r.text
    assert r.json()["institution"] == sysadmin.lgh
    assert _roster_row(sysadmin, "nimal")["institution"] == sysadmin.lgh

    # Omitted: left as it is.
    r = _patch(sysadmin, "nimal", fullName="Nimal Perera")
    assert r.json()["institution"] == sysadmin.lgh

    r = _patch(sysadmin, "nimal", institutionId=None)
    assert r.status_code == 200, r.text
    assert r.json()["institution"] is None
    assert _institution_id_of("nimal") is None

    r = _patch(sysadmin, "nimal", institutionId=str(uuid.uuid4()))
    assert (r.status_code, _code(r)) == (422, "institution_not_found")


def test_changing_the_email_keeps_the_institution(sysadmin):
    _create_account(sysadmin, "nimal@lgh.lk")
    r = _patch(sysadmin, "nimal", email="nimal@kandyclinic.lk")
    assert r.status_code == 200, r.text
    assert r.json()["institution"] == sysadmin.lgh


def test_an_unknown_institution_leaves_the_email_alone(sysadmin, identity):
    """The institution is checked before Kratos's copy of the email is."""
    _create_account(sysadmin, "nimal@lgh.lk")
    r = _patch(sysadmin, "nimal", email="nimal@kandyclinic.lk", institutionId=str(uuid.uuid4()))
    assert (r.status_code, _code(r)) == (422, "institution_not_found")
    assert identity.by_email("nimal@lgh.lk") is not None
    assert not any(method == "set_email" for method, _ in identity.calls)


def test_an_admin_sets_a_healthworkers_institution(sysadmin):
    _create_account(sysadmin, "some_admin@gmail.com", role="admin")
    sign_in(sysadmin, "some_admin")

    r = _create_account(sysadmin, "nimal@lgh.lk")
    assert r.status_code == 201, r.text
    assert r.json()["institution"] == sysadmin.lgh
    r = _patch(sysadmin, "nimal", institutionId=sysadmin.kandy["id"])
    assert r.status_code == 200, r.text
    assert r.json()["institution"] == sysadmin.kandy
    assert _roster_row(sysadmin, "nimal")["institution"] == sysadmin.kandy


def test_an_admin_cant_set_another_admins_institution(sysadmin):
    _create_account(sysadmin, "some_admin@gmail.com", role="admin")
    _create_account(sysadmin, "other_admin@gmail.com", role="admin")
    sign_in(sysadmin, "some_admin")
    r = _patch(sysadmin, "other_admin", institutionId=sysadmin.lgh["id"])
    assert (r.status_code, _code(r)) == (403, "cannot_manage_role")
    assert _institution_id_of("other_admin") is None


def test_a_change_is_recorded_in_the_auth_trail(sysadmin):
    # The trail isn't wiped between tests: only this test's events count.
    db = SessionLocal()
    try:
        since = db.query(func.max(AuthEvent.id)).scalar() or 0
    finally:
        db.close()
    _create_account(sysadmin, "nimal@lgh.lk")
    _patch(sysadmin, "nimal", institutionId=sysadmin.kandy["id"])
    # The same again changes nothing, and records nothing.
    _patch(sysadmin, "nimal", institutionId=sysadmin.kandy["id"])
    _patch(sysadmin, "nimal", institutionId=None)

    db = SessionLocal()
    try:
        events = (
            db.query(AuthEvent)
            .filter_by(event="account_institution_changed", username="nimal")
            .filter(AuthEvent.id > since)
            .order_by(AuthEvent.id)
            .all()
        )
    finally:
        db.close()
    assert [(e.actor, e.detail) for e in events] == [
        ("ops", {"from": sysadmin.lgh, "to": sysadmin.kandy}),
        ("ops", {"from": sysadmin.kandy, "to": None}),
    ]


# ── doctors ──────────────────────────────────────────────────────────
# Doctors get the email's institution when created (above), so whoever
# manages doctors must be able to change it, or an institution with a
# doctor could never be deleted.


def _legacy_doctor(client, email) -> dict:
    r = client.post("/doctors", json={
        "givenName": "Asha", "familyName": "Silva", "contact": "+94 11 555 0100",
        "email": email, "slmcRegistrationNumber": "SLMC-123",
        "qualifications": "MBBS", "practitionerAddress": "1 Test St",
        "instituteName": "Lanka General", "rubberStampImage": _PNG_1x1,
    }, headers=_csrf(client))
    assert r.status_code == 201, r.text
    return r.json()


def _onboarded_doctor(client, email) -> int:
    """A doctor who has onboarded and awaits approval; their doctor ID."""
    db = SessionLocal()
    try:
        _, raw = doctor_invites.issue_new_doctor(db, email=email, family_name=None)
    finally:
        db.close()
    r = client.post(f"/doctor-onboarding/{raw}", json={
        "givenName": "Ravi", "familyName": "Perera", "contact": "+94 11 555 0102",
        "slmcRegistrationNumber": "SLMC-456", "qualifications": "MBBS",
        "practitionerAddress": "2 Test St", "instituteName": "Kandy Clinic",
        "rubberStampImage": _PNG_1x1,
    })
    assert r.status_code == 200, r.text
    db = SessionLocal()
    try:
        return db.scalar(select(Doctor.doctor_id).where(Doctor.email == email))
    finally:
        db.close()


def _patch_doctor(client, doctor_id, **body):
    return client.patch(f"/doctors/{doctor_id}", json=body, headers=_csrf(client))


def _delete_institution(client, institution):
    return client.delete(f"/institutions/{institution['id']}", headers=_csrf(client))


def test_whoever_manages_doctors_can_set_and_clear_a_doctors_institution(sysadmin):
    doctor = _legacy_doctor(sysadmin, "asha@lgh.lk")
    assert sysadmin.get(f"/doctors/{doctor['id']}").json()["institution"] == sysadmin.lgh

    r = _patch_doctor(sysadmin, doctor["id"], institutionId=sysadmin.kandy["id"])
    assert r.status_code == 200, r.text
    assert sysadmin.get(f"/doctors/{doctor['id']}").json()["institution"] == sysadmin.kandy
    assert _roster_row(sysadmin, doctor["username"])["institution"] == sysadmin.kandy

    # Omitted: left as it is.
    _patch_doctor(sysadmin, doctor["id"], contact="+94 11 555 0199")
    assert str(_institution_id_of(doctor["username"])) == sysadmin.kandy["id"]

    # An admin manages doctors too.
    _create_account(sysadmin, "some_admin@gmail.com", role="admin")
    sign_in(sysadmin, "some_admin")
    r = _patch_doctor(sysadmin, doctor["id"], institutionId=None)
    assert r.status_code == 200, r.text
    assert sysadmin.get(f"/doctors/{doctor['id']}").json()["institution"] is None


def test_an_unknown_institution_leaves_the_doctor_alone(sysadmin, identity):
    doctor = _legacy_doctor(sysadmin, "asha@lgh.lk")
    r = _patch_doctor(
        sysadmin, doctor["id"], email="asha@kandyclinic.lk", institutionId=str(uuid.uuid4()),
    )
    assert (r.status_code, _code(r)) == (422, "institution_not_found")
    assert sysadmin.get(f"/doctors/{doctor['id']}").json()["email"] == "asha@lgh.lk"
    assert not any(method == "set_email" for method, _ in identity.calls)


def test_a_doctors_institution_can_be_deleted_once_the_doctor_is_moved(sysadmin):
    """The 409's advice is one the sys-admin can follow."""
    doctor = _legacy_doctor(sysadmin, "asha@lgh.lk")
    r = _delete_institution(sysadmin, sysadmin.lgh)
    assert (r.status_code, _code(r)) == (409, "institution_in_use")
    assert r.json()["detail"]["accounts"] == 1

    _patch_doctor(sysadmin, doctor["id"], institutionId=None)
    assert _delete_institution(sysadmin, sysadmin.lgh).status_code == 204


def test_rejecting_a_doctor_clears_their_institution(sysadmin):
    """A tombstone belongs to no institution, so it never blocks deleting
    one, and can't be given one."""
    doctor_id = _onboarded_doctor(sysadmin, "ravi@kandyclinic.lk")
    assert str(_institution_id_of("ravi")) == sysadmin.kandy["id"]
    since = _last_event_id()

    r = sysadmin.post(
        f"/doctors/{doctor_id}/reject", json={"reason": "x"}, headers=_csrf(sysadmin),
    )
    assert r.status_code == 200, r.text
    assert _institution_id_of("ravi") is None
    assert [e.detail for e in _institution_events("ravi", since)] == [
        {"from": sysadmin.kandy, "to": None},
    ]
    kandy = next(
        i for i in sysadmin.get("/institutions").json() if i["id"] == sysadmin.kandy["id"]
    )
    assert kandy["accountCount"] == 0

    r = _patch_doctor(sysadmin, doctor_id, institutionId=sysadmin.kandy["id"])
    assert (r.status_code, _code(r)) == (409, "doctor_rejected")
    assert _institution_id_of("ravi") is None
    assert _delete_institution(sysadmin, sysadmin.kandy).status_code == 204


# ── an institution deleted under the write ───────────────────────────
# An account write locks the institution it names, so this can't happen;
# should it anyway, the foreign key's refusal is the same 422 as an
# unknown institution, not a 500. The lookups return an institution that
# isn't in the database, as if deleted after them.


def _gone(*_args, **_kwargs) -> Institution:
    return Institution(id=uuid.uuid4(), name="Gone")


def test_creating_an_account_in_a_deleted_institution_is_422(sysadmin, identity, monkeypatch):
    monkeypatch.setattr(institutions, "for_account", _gone)
    r = _create_account(sysadmin, "nimal@gmail.com", institutionId=str(uuid.uuid4()))
    assert (r.status_code, _code(r)) == (422, "institution_not_found")
    # Kratos's identity went again with the failed create.
    assert identity.by_email("nimal@gmail.com") is None


def test_the_email_default_in_a_deleted_institution_is_422(sysadmin, identity, monkeypatch):
    monkeypatch.setattr(accounts_service, "institution_for_email", _gone)
    r = _create_account(sysadmin, "nimal@lgh.lk")
    assert (r.status_code, _code(r)) == (422, "institution_not_found")
    assert identity.by_email("nimal@lgh.lk") is None


def test_moving_an_account_to_a_deleted_institution_is_422(sysadmin, monkeypatch):
    _create_account(sysadmin, "nimal@lgh.lk")
    monkeypatch.setattr(institutions, "for_account", _gone)
    r = _patch(sysadmin, "nimal", institutionId=str(uuid.uuid4()), fullName="Nimal")
    assert (r.status_code, _code(r)) == (422, "institution_not_found")
    assert str(_institution_id_of("nimal")) == sysadmin.lgh["id"]


# ── the sys-admin belongs to none ────────────────────────────────────
# Its password is the way back in when an institution's sign-in fails, so
# "SSO required" (#262) must never reach it.


def _make_institution(name, domains) -> uuid.UUID:
    db = SessionLocal()
    try:
        return institutions.create(
            db, name=name, email_domains=domains, kratos_provider_ids=[],
            sso_required=False, actor="test",
        ).id
    finally:
        db.close()


def test_the_sysadmin_cant_join_an_institution(sysadmin):
    r = _patch(sysadmin, "ops", institutionId=sysadmin.lgh["id"])
    assert (r.status_code, _code(r)) == (422, "institution_not_for_sysadmin")
    assert _institution_id_of("ops") is None
    # None is what it has already.
    r = _patch(sysadmin, "ops", institutionId=None)
    assert r.status_code == 200, r.text


def test_the_sysadmin_gets_no_institution_from_its_email(client, seeded_setup_token, identity):
    """Not when the system is claimed, nor when the emergency command moves
    it to another institution's domain."""
    from app.scripts import sysadmin_setup_code

    _make_institution("Clinic", ["clinic.example"])
    _make_institution("Other Clinic", ["other.example"])
    sysadmin_signed_in(client, seeded_setup_token)  # ops@clinic.example
    assert _institution_id_of("ops") is None

    assert sysadmin_setup_code.run("ops@other.example", idp=identity) == 0
    assert _institution_id_of("ops") is None


def test_no_path_gives_the_sysadmin_an_institution(sysadmin, identity):
    db = SessionLocal()
    try:
        lgh = db.get(Institution, uuid.UUID(sysadmin.lgh["id"]))
        with pytest.raises(HTTPException) as caught:
            accounts_service.add_account(
                db, email="ops2@lgh.lk", role="sys-admin", institution_id=lgh.id,
            )
        assert caught.value.detail["error"] == "institution_not_for_sysadmin"
        with pytest.raises(HTTPException) as caught:
            institutions.set_account_institution(
                db, identity, db.get(Account, "ops"), lgh, actor="test",
            )
        assert caught.value.detail["error"] == "institution_not_for_sysadmin"
    finally:
        db.rollback()
        db.close()


def _last_event_id() -> int:
    db = SessionLocal()
    try:
        return db.query(func.max(AuthEvent.id)).scalar() or 0
    finally:
        db.close()


def _institution_events(username, since) -> list[AuthEvent]:
    db = SessionLocal()
    try:
        return (
            db.query(AuthEvent)
            .filter_by(event="account_institution_changed", username=username)
            .filter(AuthEvent.id > since)
            .order_by(AuthEvent.id)
            .all()
        )
    finally:
        db.close()
