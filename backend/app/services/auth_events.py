"""The app's half of the auth audit trail (plan §8.7).

Kratos handles credentials, so failed logins never reach the app and are in
Kratos's logs. What the app decides is recorded here, one `auth_events` row
per event, added to the caller's transaction so it commits, or rolls back,
with the change it records:

- sign-in through the OIDC callback (with `amr`), refusals at the gate and
  sign-out (#221 records these);
- every `session_version` bump, with its reason and actor
  (services/sessions.revoke_sessions records it);
- resets, disable and enable, deletes, doctor rejection, deactivation and
  purge;
- setup codes issued, and used as the webhook or the reconcile job reports;
- Kratos's password and recovery events, and what the reconcile job fixes;
- first-run setup: the claim, re-issues, completion and the emergency
  command (#223 records these);
- institutions created, changed and deleted, and an account moved between
  them (#261): an institution can require SSO of its accounts.

Rows carry the request's id and client address when there is a request.
Kept for AUTH_EVENTS_RETENTION_DAYS (a year, #240): the identity-reconcile
loop prunes older rows with `prune`.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..models import Account, AuthEvent
from ..observability import client_ip_var, request_id_var


# Actors that aren't a person's username.
ACTOR_KRATOS = "kratos"
ACTOR_RECONCILE = "reconcile"
ACTOR_CLI = "cli"
# Whoever is at a browser with no app session (POST /auth/kratos/sign-out).
ACTOR_BROWSER = "browser"
# Whoever holds the first-run setup token (§3.8).
ACTOR_SETUP_TOKEN = "setup-token"

# Events. Strings, not an enum in the schema, so a later issue adds one
# without a migration.
SESSIONS_REVOKED = "sessions_revoked"
PASSWORD_CHANGED = "password_changed"
RECOVERED = "recovered"
PASSWORD_RESET = "password_reset"
SETUP_CODE_ISSUED = "setup_code_issued"
SETUP_CODE_USED = "setup_code_used"
ACCOUNT_DISABLED = "account_disabled"
ACCOUNT_ENABLED = "account_enabled"
ACCOUNT_DELETED = "account_deleted"
DOCTOR_REJECTED = "doctor_rejected"
DOCTOR_DEACTIVATED = "doctor_deactivated"
DOCTOR_REACTIVATED = "doctor_reactivated"
DOCTOR_PURGED = "doctor_purged"
IDENTITY_STATE_RESTORED = "identity_state_restored"
IDENTITY_EMAIL_RESTORED = "identity_email_restored"
IDENTITY_DELETED = "identity_deleted"
# A browser ended the Kratos session it held (routers/kratos_session.py).
KRATOS_SESSION_ENDED = "kratos_session_ended"
# For #221 and #223.
SIGNED_IN = "signed_in"
SIGN_IN_REFUSED = "sign_in_refused"
SIGNED_OUT = "signed_out"
# First-run setup (§3.8): the token named the sys-admin; their first
# sign-in ended setup.
SETUP_CLAIMED = "setup_claimed"
SETUP_COMPLETED = "setup_completed"
# Institutions (#261): they decide how their accounts may sign in (§9.3),
# so who changed them, and which accounts belong to which, is recorded.
INSTITUTION_CREATED = "institution_created"
INSTITUTION_UPDATED = "institution_updated"
INSTITUTION_DELETED = "institution_deleted"
ACCOUNT_INSTITUTION_CHANGED = "account_institution_changed"
# Institution sign-in (#262): the first link an account signed in with
# was accepted as its own, and an admin reset them (§9.3).
SSO_LINK_ACCEPTED = "sso_link_accepted"
SSO_LINKS_RESET = "sso_links_reset"


def record(
    db: Session,
    event: str,
    *,
    account: Account | None = None,
    username: str | None = None,
    identity_id: uuid.UUID | None = None,
    actor: str | None = None,
    reason: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuthEvent:
    """Add an event to `db`'s transaction; the caller commits.

    `account` fills in the username and identity; pass them yourself when
    the account is already gone. Never put a secret in `detail`.
    """
    if account is not None:
        username = username or account.username
        identity_id = identity_id or account.kratos_identity_id
    row = AuthEvent(
        event=event,
        username=username,
        kratos_identity_id=identity_id,
        actor=actor,
        reason=reason,
        detail=detail or {},
        ip=client_ip_var.get(),
        request_id=request_id_var.get(),
    )
    db.add(row)
    return row


def prune(db: Session, *, keep_days: int, now: datetime | None = None) -> int:
    """Delete events older than `keep_days` days; the caller commits.

    Returns how many went. `keep_days` of 0 or less keeps everything.
    Uses the index on `occurred_at`, so a run with nothing to delete is
    cheap.
    """
    if keep_days <= 0:
        return 0
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=keep_days)
    result = db.execute(delete(AuthEvent).where(AuthEvent.occurred_at < cutoff))
    return result.rowcount or 0
