"""Public doctor-onboarding endpoints — token-authenticated, no session.

A doctor invited by email receives a link of the form

    {FRONTEND_BASE_URL}/doctor-onboarding/{raw_token}

The frontend mounts a page at that path which:
  1. GETs /doctor-onboarding/{token} — verifies the token is live.
  2. POSTs /doctor-onboarding/{token} with the full profile. The response
     carries a setup code, and the page continues to /recovery, where the
     doctor chooses a password in Kratos (plan §3.3, D28).

Only new-doctor invites live here. An existing doctor's setup code (a
"rotation" invite) is redeemed on /recovery, so those tokens 404.

These endpoints intentionally bypass our normal auth + CSRF stack: the
doctor isn't logged in yet, and there is no session cookie to defend.
The raw token (32 bytes of url-safe entropy) IS the credential, and
its single-use lifecycle is enforced inside services/doctor_invites.py.

Setup gate: post-init this path passes through normally (no `/setup/`
prefix). Pre-init the gate 409s setup_required, which is correct —
no doctors exist before first-run setup completes.
"""
from __future__ import annotations

import logging
from typing import Any, TypeVar

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from ..deps import db_dep
from ..errors import unprocessable
from ..schemas import (
    DoctorOnboardingDone,
    DoctorOnboardingPeek,
    DoctorOnboardingSubmit,
)
from ..services import doctor_invites as invites
from ..services import setup_codes
from ..services.identity import IdentityProvider, get_identity_provider
from ..services.signature import decode_rubber_stamp, decode_signature


_logger = logging.getLogger("haputele.doctor_onboarding")

router = APIRouter(prefix="/doctor-onboarding", tags=["doctor-onboarding"])

_M = TypeVar("_M", bound=BaseModel)


def _parse_body(model: type[_M], payload: dict[str, Any]) -> _M:
    """`model_validate`, but with FastAPI's error envelope instead of a 500.

    This is the one endpoint that parses its body by hand — the schema is
    chosen by the invite's mode, which lives in the database — so nothing
    has already turned a Pydantic error into an HTTP response for us. Left
    alone, a ValidationError is not a RequestValidationError and so misses
    main.py's 422 handler entirely, escaping to the catch-all as a 500. On a
    public, unauthenticated endpoint, for input the caller fully controls.

    Re-raising as RequestValidationError routes it through the very handler
    FastAPI uses for every ordinary body model, so a hand-parsed body and a
    framework-parsed one produce identical 422s.

    HTTPException is deliberately NOT caught: Pydantic lets non-ValueError
    exceptions through untouched, so a validator that raises one keeps its
    specific code instead of collapsing into a generic `validation_failed`.
    """
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(), body=payload) from exc


@router.get("/{token}", response_model=DoctorOnboardingPeek)
def peek(token: str, db: Session = Depends(db_dep)) -> DoctorOnboardingPeek:
    """Validate the token and return non-sensitive context for the page:
    the invited email (shown read-only) and the family-name hint.

    A 404 here means the token is unknown / expired / already consumed —
    the frontend should render a generic "this link isn't valid" screen.
    """
    invite = invites.lookup_live(db, raw_token=token)
    return DoctorOnboardingPeek(email=invite.email, familyName=invite.family_name)


@router.post("/{token}", response_model=DoctorOnboardingDone)
def complete(
    token: str,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> DoctorOnboardingDone:
    """Consume the token: create the identity, the Account and the Doctor
    row (approved_at = NULL — admin must approve next), link the invite,
    and return a setup code to this browser (plan §3.3). The doctor
    chooses a password with it, but can NOT sign in until the admin
    clicks Approve.
    """
    # The body arrives as a raw dict and is parsed after this check (see
    # _parse_body), so a dead link 404s whatever is sent.
    invites.lookup_live(db, raw_token=token)

    # New-doctor flow: validate the full payload. Email is intentionally
    # not part of the submission — the invite owns that value.
    submission = _parse_body(DoctorOnboardingSubmit, payload)
    try:
        stamp_bytes = decode_rubber_stamp(submission.rubberStampImage)
    except HTTPException:
        raise  # let rubber_stamp_too_large / invalid_rubber_stamp_image propagate as-is
    except Exception as exc:
        raise unprocessable("invalid_rubber_stamp_image", detail=str(exc))

    # Optional saved e-signature — decoded here so a bad image fails the
    # onboarding submit cleanly rather than deep in the service.
    signature_bytes = (
        decode_signature(submission.defaultSignatureImage)
        if submission.defaultSignatureImage
        else None
    )

    # Institute phone is optional; normalise blank/whitespace to None.
    institute_contact = (submission.instituteContact or "").strip() or None

    doctor, code = invites.consume_new_doctor(
        db,
        idp,
        raw_token=token,
        profile={
            "givenName": submission.givenName.strip(),
            "familyName": submission.familyName.strip(),
            "contact": submission.contact.strip(),
            "slmcRegistrationNumber": submission.slmcRegistrationNumber.strip(),
            "qualifications": submission.qualifications.strip(),
            "practitionerAddress": submission.practitionerAddress.strip(),
            "instituteName": submission.instituteName.strip(),
            "instituteContact": institute_contact,
        },
        rubber_stamp=stamp_bytes,
        default_signature=signature_bytes,
    )
    _logger.info(
        "new doctor self-onboarded (awaiting approval): doctor_id=%s username=%s",
        doctor.doctor_id, doctor.username,
    )
    # Shown, never emailed: the browser holding the invite gets it.
    return DoctorOnboardingDone(setup=setup_codes.shown(code) if code else None)
