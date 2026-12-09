"""One-shot demo seeder for a doctor's setup code.

Usage (from inside the api container, with the Ory profile running):

    docker compose exec api python -m app.scripts.demo_invite <doctor_email>

Steps it performs, all idempotent:

  1. Verifies system_config.initialized_at IS NOT NULL. If the wizard
     hasn't been run yet, exits 1 with a hint to visit /setup first.
  2. Creates a `demo-admin@haputele.local` admin account and its Kratos
     identity, if missing, and prints a setup code for it.
  3. Creates an approved demo doctor with the email argument and its
     identity, if missing.
  4. Issues the doctor a setup code (revoking any prior live one), emails
     it via Resend, and prints the code and the /recovery link so the
     operator can use them without waiting for the inbox.

Requires RESEND_API_KEY + RESEND_FROM + FRONTEND_BASE_URL, and Kratos at
KRATOS_ADMIN_URL; exits with a clear message if any is missing.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.models import Account, Doctor
from app.services import doctor_invites as invites
from app.services import setup_codes
from app.services.accounts import add_account, commit, new_identity
from app.services.auth_events import ACTOR_CLI
from app.services.email import is_configured
from app.services.identity import IdentityError, get_identity_provider
from app.services.storage import object_key, put_bytes
from app.services.system_config import get_system_config, load_system_config


_DEMO_ADMIN_EMAIL = f"demo-admin@{settings.PLACEHOLDER_EMAIL_DOMAIN}"
# The smallest valid PNG, so the doctor has the rubber stamp §1.7 requires.
_STAMP = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)


def _ensure_account(db, idp, *, email: str, role: str) -> Account:
    existing = db.scalar(select(Account).where(Account.email == email))
    if existing is not None:
        print(f"  ✓ {role} already exists: {existing.username} <{email}>")
        return existing
    with new_identity(idp, email) as identity_id:
        account = add_account(db, email=email, role=role, kratos_identity_id=identity_id)
        if role == "doctor":
            stamp_key = object_key("doctors/stamps", "png")
            put_bytes(stamp_key, _STAMP, "image/png")
            now = datetime.now(timezone.utc)
            db.add(Doctor(
                username=account.username,
                given_name="Demo", family_name="Doctor",
                contact="+94 11 000 0000", email=email,
                slmc_registration_number="SLMC-DEMO", qualifications="MBBS",
                practitioner_address="Demo Address",
                institute_name="Demo Clinic", institute_contact="+94 11 111 1111",
                rubber_stamp_key=stamp_key, active=True,
                created_at=now, approved_at=now,
            ))
        commit(db)
    print(f"  ✓ created {role}: {account.username} <{email}>")
    return account


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email", help="Doctor's email address (recipient of the setup code)")
    args = parser.parse_args(argv)
    email = args.email.strip().lower()

    db = SessionLocal()
    idp = get_identity_provider()
    try:
        load_system_config(db)
        if not get_system_config().is_initialized:
            print(
                "ERROR: system_config not initialized. Walk through the /setup "
                "wizard first (visit http://localhost:3000/setup and use the "
                "token printed in the api container logs).",
                file=sys.stderr,
            )
            return 1
        if not is_configured() or not settings.FRONTEND_BASE_URL:
            print(
                "ERROR: email service not configured. Set RESEND_API_KEY, "
                "RESEND_FROM and FRONTEND_BASE_URL in the project-root .env, "
                "then `docker compose up`.",
                file=sys.stderr,
            )
            return 1

        print("Seeding demo accounts:")
        admin = _ensure_account(db, idp, email=_DEMO_ADMIN_EMAIL, role="admin")
        admin_code = setup_codes.issue(db, idp, admin, actor=ACTOR_CLI)
        doctor_account = _ensure_account(db, idp, email=email, role="doctor")
        doctor = db.scalar(select(Doctor).where(Doctor.username == doctor_account.username))
        assert doctor is not None

        print()
        print("Issuing the doctor's setup code + sending email…")
        _, code = invites.issue_rotation(db, idp, doctor_id=doctor.doctor_id, actor=ACTOR_CLI)
        out = setup_codes.deliver(
            db, code,
            role="doctor", to=doctor.email, want_email=True,
            template="doctor_invite", subject="Choose your password",
            context={"mode": "rotation", "family_name": doctor.family_name, "reset": False},
            tags={"kind": "doctor.invite", "doctor_id": str(doctor.doctor_id)},
        )
        print(f"  ✓ delivery: {out.delivery} → {doctor.email}")
        print()
        print("=" * 70)
        print("If you don't want to wait for the email, open this and enter the code:")
        print(f"  {setup_codes.link(code)}   code: {code.code}")
        print()
        print(f"Admin ({admin.email}), for re-issue testing:")
        print(f"  {setup_codes.link(admin_code)}   code: {admin_code.code}")
        print("=" * 70)
        return 0
    except IdentityError as exc:
        print(f"ERROR: Kratos is unavailable at {settings.KRATOS_ADMIN_URL}: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
