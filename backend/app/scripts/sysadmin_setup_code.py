"""Emergency access for a locked-out sys-admin (plan §3.8, D29).

    docker compose exec api python -m app.scripts.sysadmin_setup_code [--email NEW]

Only the sys-admin manages admins and itself (#215), so if they're locked
out (they left, have no mailbox, or have a placeholder address), nobody in
the app can help. This runs a reset on the sys-admin (§3.3): their sessions
end, their identity is replaced, which takes any password and earlier code
with it, and a new setup code is printed with its link. With `--email`,
their login email changes first.

It's deliberately not a web endpoint: shell access to the server is the
trust the setup token already relies on. It refuses on an unclaimed system,
where the setup token is the way in. The audit trail records actor `cli`.
"""
from __future__ import annotations

import argparse
import sys
from datetime import timedelta

from fastapi import HTTPException

from app.config import settings
from app.database import SessionLocal
from app.observability import configure_logging
from app.services import auth_events, first_run, setup_codes
from app.services.accounts import EmailTaken, change_email, email_in_use
from app.services.credentials import validate_new_email
from app.services.identity import IdentityError, IdentityProvider, get_identity_provider
from app.services.system_config import load_system_config


def run(email: str | None, *, idp: IdentityProvider | None = None) -> int:
    idp = idp or get_identity_provider()
    # Like a re-issue: one change to the sys-admin's identity at a time,
    # and a first sign-in through the identity it replaces doesn't
    # complete setup.
    with first_run.setup_lock():
        return _run(email, idp)


def _run(email: str | None, idp: IdentityProvider) -> int:
    db = SessionLocal()
    try:
        state = load_system_config(db).state
        if state == "unclaimed":
            print(
                "Setup hasn't been claimed: open the setup wizard (/setup) with the "
                "setup token from the api log.", file=sys.stderr,
            )
            return 2
        found = first_run.sysadmins(db)
        if not found:
            print("There's no sys-admin account.", file=sys.stderr)
            return 2
        account = found[0]
        email = email or account.email
        if email is None:
            print("The sys-admin has no login email: run again with --email.", file=sys.stderr)
            return 2
        if email != account.email and email_in_use(db, email, username=account.username):
            print(f"Another account already uses {email}.", file=sys.stderr)
            return 2
        try:
            # An identity under the email that no account holds, such as
            # one a timed-out run left, is deleted first. Once setup is
            # complete, accounts are created without the setup lock, so
            # only one older than reconcile's orphan grace counts.
            grace = timedelta(minutes=settings.IDENTITY_RECONCILE_ORPHAN_GRACE_MINUTES)
            first_run.clear_leftover_identity(
                db, idp, email, keep=account.kratos_identity_id,
                min_age=grace if state == "ready" else None,
            )
        except first_run.LeftoverTooNew:
            print(
                f"Kratos has a new identity for {email} that no account holds yet. If "
                f"no account is being created with that email, run the command again in "
                f"{settings.IDENTITY_RECONCILE_ORPHAN_GRACE_MINUTES} minutes.",
                file=sys.stderr,
            )
            return 2
        except first_run.EmailHeld:
            print(f"Another account already uses {email}.", file=sys.stderr)
            return 2
        if email != account.email:
            # Committed with the reset's first commit, which ends their sessions.
            change_email(db, account, email)
        try:
            setup_codes.reset_credentials(db, idp, account, actor=auth_events.ACTOR_CLI)
        except EmailTaken:
            # The rollback reloaded account.email; name the one asked for.
            print(f"Another account, or a Kratos identity, already uses {email}.", file=sys.stderr)
            return 2
        code = setup_codes.issue(db, idp, account, actor=auth_events.ACTOR_CLI)
        print(
            f"\nSetup code for sys-admin {account.username} <{account.email}>\n\n"
            f"    {code.code}\n\n"
            f"Open {setup_codes.link(code)}\n"
            f"and enter the code to choose a password. It works once, until "
            f"{code.expires_at:%Y-%m-%d %H:%M} UTC.\n"
            f"Their earlier password and sessions no longer work.\n",
        )
        return 0
    except IdentityError as exc:
        # The reset may have got part way: sessions ended, the old identity
        # deleted, a new email saved. Running it again finishes the job.
        print(
            f"Couldn't reach Kratos: {exc}. No setup code was issued, but the sys-admin's "
            f"sessions and old password may already have ended. Run the command again.",
            file=sys.stderr,
        )
        return 1
    finally:
        db.close()


def _email(value: str) -> str:
    try:
        return validate_new_email(value)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        raise argparse.ArgumentTypeError(str(detail.get("error", "email_invalid"))) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print a new setup code for the sys-admin (emergency access, §3.8).",
    )
    parser.add_argument("--email", type=_email, help="change the sys-admin's login email first")
    args = parser.parse_args(argv)
    configure_logging()
    return run(args.email)


if __name__ == "__main__":
    sys.exit(main())
