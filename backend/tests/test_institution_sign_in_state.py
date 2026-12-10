"""Who has linked their institution account (#273, plan §9.3).

`institutions.link_state` is the rule the sign-in callback refuses by; the
account panels show it per person, and the Institutions screen counts it
before "SSO required" is turned on:
- GET /accounts/{username}/institution-sign-in and
  GET /doctors/{id}/institution-sign-in: `linked`, `not_linked`,
  `needs_reset`, `not_set_up` with no identity yet, or `unknown` when
  Kratos doesn't answer; null for no institution. Only for whoever
  manages the account.
- GET /institutions/{id}/readiness: the institution's accounts that can
  sign in counted by state, looked up in Kratos a hundred at a time (a
  failed hundred is `unknown`); the others counted apart. Sys-admin only.

Kratos's links come from the fake identity provider.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from app.database import SessionLocal
from app.models import Account, Doctor, Institution
from app.services import institutions
from app.services.identity import FakeIdentity, IdentityUnavailable
from tests.cookies import sign_in as signed_in_as


# ── helpers ──────────────────────────────────────────────────────────


def _institution(name: str, providers: list[str], *, sso_required: bool = False) -> Institution:
    db = SessionLocal()
    try:
        institution = Institution(
            name=name, slug=name.lower().replace(" ", "-"),
            email_domains=[f"{name.lower().replace(' ', '')}.example"],
            kratos_provider_ids=providers, sso_required=sso_required,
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
    accepted: list[str] | None = None, with_identity: bool = True,
) -> uuid.UUID | None:
    """An account that has accepted `accepted`, and its identity in the
    fake Kratos holding `links`."""
    identity_id = uuid.uuid4() if with_identity else None
    email = f"{username}@clinic.example"
    if identity_id is not None:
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


def _doctor(identity, username: str, institution: Institution | None, **links) -> int:
    _account(identity, username, role="doctor", institution=institution, **links)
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
        return doctor.doctor_id
    finally:
        db.close()


def _seed(username: str, role: str) -> None:
    db = SessionLocal()
    try:
        db.add(Account(username=username, role=role, email=f"{username}@staff.example"))
        db.commit()
    finally:
        db.close()


def _as(client, role: str) -> None:
    _seed("caller", role)
    signed_in_as(client, "caller")


def _calls(identity, method: str) -> list:
    return [arg for name, arg in identity.calls if name == method]


@pytest.fixture
def clinic(identity, initialized_system) -> Institution:
    """Dev Clinic, provider `dev-clinic` (Kratos offers it and another
    institution's), without "SSO required" yet."""
    identity.oidc_providers = {"dev-clinic", "other-clinic"}
    return _institution("Dev Clinic", ["dev-clinic"])


# Each way an identity's links can stand: (links held, accepted, state).
CASES = [
    pytest.param([], [], "not_linked", id="never-linked"),
    pytest.param([], ["dev-clinic:me"], "not_linked", id="unlinked-after-accepting"),
    pytest.param(["dev-clinic:me"], ["dev-clinic:me"], "linked", id="accepted"),
    pytest.param(["dev-clinic:me"], [], "linked", id="first-use-pending"),
    pytest.param(["dev-clinic:other"], ["dev-clinic:me"], "needs_reset", id="replaced"),
    pytest.param(["other-clinic:me"], [], "needs_reset", id="another-institutions"),
    pytest.param(
        ["dev-clinic:me", "dev-clinic:intruder"], ["dev-clinic:me"], "needs_reset",
        id="a-second-beside-the-accepted",
    ),
    pytest.param(["dev-clinic:a", "dev-clinic:b"], [], "needs_reset", id="two-none-accepted"),
    pytest.param(
        ["dev-clinic:me", "other-clinic:me"], [], "needs_reset", id="own-and-foreign",
    ),
    pytest.param(["dev-clinic:"], [], "needs_reset", id="no-subject"),
]


# ── the rule ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("held, accepted, state", CASES)
def test_link_state(held, accepted, state):
    assert institutions.link_state(held, accepted, ["dev-clinic"]) == state


@pytest.mark.parametrize("held, accepted, state", CASES)
def test_the_state_is_what_a_password_sign_in_is_refused_by(
    identity, clinic, held, accepted, state,
):
    """Under "SSO required", a password sign-in is refused by the same
    rule the panels show: `not_linked` is sent to link, `linked` to sign
    in with the institution, `needs_reset` to an admin."""
    identity_id = _account(identity, "someone", institution=clinic, links=held, accepted=accepted)
    db = SessionLocal()
    try:
        db.get(Institution, clinic.id).sso_required = True
        db.commit()
        account = db.get(Account, "someone")
        assert institutions.sign_in_state(db, identity, account) == state
        refusal = institutions.check_sign_in(db, identity, account, identity_id, ["password"])
    finally:
        db.close()
    assert refusal is not None
    assert refusal.code == {
        "not_linked": "sso_link_needed",
        "linked": "sso_required",
        "needs_reset": "sso_link_unrecognised",
    }[state]


@pytest.mark.parametrize("held, accepted, state", CASES)
def test_only_linked_signs_in_with_the_institution(identity, clinic, held, accepted, state):
    identity_id = _account(identity, "someone", institution=clinic, links=held, accepted=accepted)
    db = SessionLocal()
    try:
        db.get(Institution, clinic.id).sso_required = True
        db.commit()
        account = db.get(Account, "someone")
        refusal = institutions.check_sign_in(db, identity, account, identity_id, ["oidc"])
        db.rollback()
    finally:
        db.close()
    assert (refusal is None) == (state == "linked")


# ── one person: GET /accounts/{username}/institution-sign-in ─────────


@pytest.mark.parametrize("held, accepted, state", CASES)
def test_an_accounts_institution_sign_in(client, identity, clinic, held, accepted, state):
    identity_id = _account(identity, "someone", institution=clinic, links=held, accepted=accepted)
    _as(client, "admin")
    r = client.get("/accounts/someone/institution-sign-in")
    assert r.status_code == 200, r.text
    assert r.json() == {"state": state}
    # One Kratos call, for this identity; nothing changes.
    assert _calls(identity, "oidc_links") == [identity_id]
    db = SessionLocal()
    try:
        assert list(db.get(Account, "someone").sso_links) == accepted
    finally:
        db.close()


def test_kratos_down_is_unknown(client, identity, clinic):
    _account(identity, "someone", institution=clinic, links=["dev-clinic:me"])
    identity.fail.add("oidc_links")
    _as(client, "admin")
    r = client.get("/accounts/someone/institution-sign-in")
    assert r.status_code == 200, r.text
    assert r.json() == {"state": "unknown"}


def test_no_institution_is_null_and_asks_kratos_nothing(client, identity, clinic):
    _account(identity, "someone", links=["dev-clinic:me"])
    _as(client, "admin")
    r = client.get("/accounts/someone/institution-sign-in")
    assert r.status_code == 200, r.text
    assert r.json() == {"state": None}
    assert _calls(identity, "oidc_links") == []


def test_an_account_without_an_identity_is_not_set_up(client, identity, clinic):
    """No setup code used yet: nothing to sign in with, so nothing to link
    from, and no "ask them to link" they can't follow."""
    _account(identity, "someone", institution=clinic, with_identity=False)
    _as(client, "admin")
    assert client.get("/accounts/someone/institution-sign-in").json() == {"state": "not_set_up"}
    assert _calls(identity, "oidc_links") == []


def test_a_doctor_without_an_identity_is_not_set_up(client, identity, clinic):
    doctor_id = _doctor(identity, "dr_perera", clinic, with_identity=False)
    _as(client, "admin")
    assert client.get(f"/doctors/{doctor_id}/institution-sign-in").json() == {"state": "not_set_up"}


def test_a_reset_leaves_them_not_linked(client, identity, clinic):
    _account(
        identity, "someone", institution=clinic,
        links=["dev-clinic:me", "dev-clinic:intruder"], accepted=["dev-clinic:me"],
    )
    _as(client, "admin")
    assert client.get("/accounts/someone/institution-sign-in").json() == {"state": "needs_reset"}
    r = client.post(
        "/accounts/someone/reset-institution-sign-in",
        headers={"X-CSRF-Token": client.cookies.get("csrf_token")},
    )
    assert r.status_code == 200, r.text
    assert client.get("/accounts/someone/institution-sign-in").json() == {"state": "not_linked"}


@pytest.mark.parametrize("caller, target, status", [
    ("admin", "healthworker", 200),
    ("admin", "admin", 403),
    ("sys-admin", "admin", 200),
    ("sys-admin", "healthworker", 200),
    ("healthworker", "healthworker", 403),
    ("doctor", "healthworker", 403),
    # A doctor's is on /doctors.
    ("sys-admin", "doctor", 403),
])
def test_only_who_manages_the_account_sees_it(client, identity, clinic, caller, target, status):
    _account(identity, "target", role=target, institution=clinic, links=["dev-clinic:me"])
    _as(client, caller)
    r = client.get("/accounts/target/institution-sign-in")
    assert r.status_code == status, r.text
    if status == 200:
        assert r.json() == {"state": "linked"}
    else:
        assert _calls(identity, "oidc_links") == []


def test_signed_out_is_401_and_unknown_account_404(client, identity, clinic):
    assert client.get("/accounts/nobody/institution-sign-in").status_code == 401
    _as(client, "admin")
    r = client.get("/accounts/nobody/institution-sign-in")
    assert (r.status_code, r.json()["detail"]["error"]) == (404, "account_not_found")


# ── one doctor: GET /doctors/{id}/institution-sign-in ────────────────


@pytest.mark.parametrize("held, accepted, state", [
    pytest.param([], [], "not_linked", id="not-linked"),
    pytest.param(["dev-clinic:dr"], ["dev-clinic:dr"], "linked", id="linked"),
    pytest.param(["dev-clinic:x"], ["dev-clinic:dr"], "needs_reset", id="needs-reset"),
])
def test_a_doctors_institution_sign_in(client, identity, clinic, held, accepted, state):
    doctor_id = _doctor(identity, "dr_perera", clinic, links=held, accepted=accepted)
    _as(client, "admin")
    r = client.get(f"/doctors/{doctor_id}/institution-sign-in")
    assert r.status_code == 200, r.text
    assert r.json() == {"state": state}


def test_a_doctors_with_kratos_down_is_unknown(client, identity, clinic):
    doctor_id = _doctor(identity, "dr_perera", clinic, links=["dev-clinic:dr"])
    identity.fail.add("oidc_links")
    _as(client, "sys-admin")
    assert client.get(f"/doctors/{doctor_id}/institution-sign-in").json() == {"state": "unknown"}


def test_a_doctor_without_an_institution_is_null(client, identity, clinic):
    doctor_id = _doctor(identity, "dr_perera", None)
    _as(client, "admin")
    assert client.get(f"/doctors/{doctor_id}/institution-sign-in").json() == {"state": None}


@pytest.mark.parametrize("caller, status", [
    ("admin", 200), ("sys-admin", 200), ("healthworker", 403), ("doctor", 403),
])
def test_who_sees_a_doctors(client, identity, clinic, caller, status):
    doctor_id = _doctor(identity, "dr_perera", clinic, links=["dev-clinic:dr"])
    _as(client, caller)
    r = client.get(f"/doctors/{doctor_id}/institution-sign-in")
    assert r.status_code == status, r.text


def test_an_unknown_doctor_is_404(client, identity, clinic):
    _as(client, "admin")
    r = client.get("/doctors/999999/institution-sign-in")
    assert (r.status_code, r.json()["detail"]["error"]) == (404, "doctor_not_found")


def test_the_doctor_detail_asks_kratos_nothing(client, identity, clinic, monkeypatch):
    """The state is asked for on its own: the doctor's page, which doctors
    and healthworkers read too, doesn't wait on Kratos."""
    from app.routers import doctors

    monkeypatch.setattr(doctors, "get_bytes", lambda key: b"")
    doctor_id = _doctor(identity, "dr_perera", clinic, links=["dev-clinic:dr"])
    _as(client, "admin")
    r = client.get(f"/doctors/{doctor_id}")
    assert r.status_code == 200, r.text
    assert "state" not in r.json()
    assert _calls(identity, "oidc_links") == []


# ── the institution: GET /institutions/{id}/readiness ────────────────


def _readiness(client, institution: Institution):
    r = client.get(f"/institutions/{institution.id}/readiness")
    assert r.status_code == 200, r.text
    return r.json()


def _update(model, key, **values) -> None:
    db = SessionLocal()
    try:
        row = db.get(model, key)
        for name, value in values.items():
            setattr(row, name, value)
        db.commit()
    finally:
        db.close()


def test_readiness_counts_the_institutions_people(client, identity, clinic):
    other = _institution("Other Clinic", ["other-clinic"])
    _account(identity, "a_linked", institution=clinic, links=["dev-clinic:a"], accepted=["dev-clinic:a"])
    _account(identity, "b_pending", institution=clinic, links=["dev-clinic:b"])
    _account(identity, "c_never", institution=clinic)
    _account(identity, "d_unlinked", institution=clinic, accepted=["dev-clinic:d"])
    _account(identity, "e_replaced", institution=clinic, links=["dev-clinic:x"], accepted=["dev-clinic:e"])
    _account(identity, "f_foreign", institution=clinic, links=["other-clinic:f"])
    # Awaiting approval: they'll sign in once approved, so they count.
    awaiting = _doctor(identity, "g_dr_awaiting", clinic)
    _update(Doctor, awaiting, approved_at=None)
    # Can't sign in either way, so they're counted apart.
    _account(identity, "h_no_identity", institution=clinic, with_identity=False)
    _account(identity, "i_disabled", institution=clinic)
    _update(Account, "i_disabled", disabled_at=datetime.now(timezone.utc))
    _update(Doctor, _doctor(identity, "j_dr_deactivated", clinic), active=False)
    # Not this institution's.
    _account(identity, "k_elsewhere", institution=other, links=["other-clinic:k"])
    _account(identity, "l_nowhere", links=["dev-clinic:l"])
    _as(client, "sys-admin")

    assert _readiness(client, clinic) == {
        "people": 7, "checked": 7,
        "linked": 2, "notLinked": 3, "needsReset": 2, "unknown": 0,
        "notCounted": 3, "partial": False,
    }
    # One Kratos call for all of them, never one each, and none about
    # those not counted.
    db = SessionLocal()
    try:
        expected = [
            db.get(Account, n).kratos_identity_id for n in (
                "a_linked", "b_pending", "c_never", "d_unlinked", "e_replaced", "f_foreign",
                "g_dr_awaiting",
            )
        ]
    finally:
        db.close()
    assert _calls(identity, "oidc_links_by_identity") == [expected]
    assert _calls(identity, "oidc_links") == []
    assert _readiness(client, other)["linked"] == 1


def test_readiness_with_only_those_who_cant_sign_in(client, identity, clinic):
    """Nobody to wait for: it says so, rather than "everyone has linked"
    or "nobody belongs to it"."""
    _account(identity, "a", institution=clinic, with_identity=False)
    _account(identity, "b", institution=clinic, links=["dev-clinic:b"])
    _update(Account, "b", disabled_at=datetime.now(timezone.utc))
    _as(client, "sys-admin")
    assert _readiness(client, clinic) == {
        "people": 0, "checked": 0,
        "linked": 0, "notLinked": 0, "needsReset": 0, "unknown": 0,
        "notCounted": 2, "partial": False,
    }
    assert _calls(identity, "oidc_links_by_identity") == []


def test_readiness_of_an_institution_with_nobody(client, identity, clinic):
    _as(client, "sys-admin")
    assert _readiness(client, clinic) == {
        "people": 0, "checked": 0,
        "linked": 0, "notLinked": 0, "needsReset": 0, "unknown": 0,
        "notCounted": 0, "partial": False,
    }
    assert _calls(identity, "oidc_links_by_identity") == []


def test_readiness_with_kratos_down_is_unknown_and_partial(client, identity, clinic):
    _account(identity, "a", institution=clinic, links=["dev-clinic:a"])
    _account(identity, "b", institution=clinic)
    identity.fail.add("oidc_links_by_identity")
    _as(client, "sys-admin")
    assert _readiness(client, clinic) == {
        "people": 2, "checked": 2,
        "linked": 0, "notLinked": 0, "needsReset": 0, "unknown": 2,
        "notCounted": 0, "partial": True,
    }


def test_readiness_keeps_what_kratos_answered_when_one_batch_fails(
    client, identity, clinic, monkeypatch,
):
    """A hundred at a time: one that fails leaves only its own people
    unknown."""
    monkeypatch.setattr(institutions, "READINESS_BATCH_SIZE", 2)
    _account(identity, "a", institution=clinic, links=["dev-clinic:a"])
    _account(identity, "b", institution=clinic)
    _account(identity, "c", institution=clinic, links=["dev-clinic:c"])
    _account(identity, "d", institution=clinic, links=["dev-clinic:d"])
    _account(identity, "e", institution=clinic, links=["other-clinic:e"])
    lookup = identity.oidc_links_by_identity
    asked: list[list[uuid.UUID]] = []

    def second_fails(identity_ids):
        asked.append(list(identity_ids))
        if len(asked) == 2:
            raise IdentityUnavailable("the second batch (test)")
        return lookup(identity_ids)

    monkeypatch.setattr(identity, "oidc_links_by_identity", second_fails)
    _as(client, "sys-admin")
    assert _readiness(client, clinic) == {
        "people": 5, "checked": 5,
        # a; b; e: c and d were in the batch that failed.
        "linked": 1, "notLinked": 1, "needsReset": 1, "unknown": 2,
        "notCounted": 0, "partial": True,
    }
    assert [len(batch) for batch in asked] == [2, 2, 1]


def test_readiness_checks_at_most_its_cap(client, identity, clinic, monkeypatch):
    monkeypatch.setattr(institutions, "READINESS_MAX_PEOPLE", 2)
    for name in ("a", "b", "c"):
        _account(identity, name, institution=clinic, links=[f"dev-clinic:{name}"])
    _as(client, "sys-admin")
    assert _readiness(client, clinic) == {
        "people": 3, "checked": 2,
        "linked": 2, "notLinked": 0, "needsReset": 0, "unknown": 0,
        "notCounted": 0, "partial": True,
    }
    # The first by username.
    [asked] = _calls(identity, "oidc_links_by_identity")
    db = SessionLocal()
    try:
        assert asked == [db.get(Account, n).kratos_identity_id for n in ("a", "b")]
    finally:
        db.close()


@pytest.mark.parametrize("caller", ["admin", "healthworker", "doctor"])
def test_readiness_is_the_sys_admins(client, identity, clinic, caller):
    _account(identity, "a", institution=clinic, links=["dev-clinic:a"])
    _as(client, caller)
    r = client.get(f"/institutions/{clinic.id}/readiness")
    assert r.status_code == 403, r.text
    assert _calls(identity, "oidc_links_by_identity") == []


def test_readiness_of_an_unknown_institution_is_404(client, identity, clinic):
    _as(client, "sys-admin")
    r = client.get(f"/institutions/{uuid.uuid4()}/readiness")
    assert (r.status_code, r.json()["detail"]["error"]) == (404, "institution_not_found")
