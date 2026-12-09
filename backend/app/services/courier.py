"""Delivering Kratos's mail (plan §3.5).

Kratos decides what to send and when; the app delivers it. Kratos's courier
uses its HTTP strategy: for each message it posts the JsonNet body in
`ory/kratos/courier.jsonnet` to the internal listener's
`/internal/kratos/courier` [verified-live, #222]. Today the only message is
the 6-digit self-service recovery code (`recovery_code_valid`, 15 minutes): verification and
registration are off, unknown addresses get no mail
(`notify_unknown_recipients: false`), and setup codes are admin-issued and
never mailed by Kratos.

For each message the app:

- drops it for a placeholder address (D24) or a suppressed one: Kratos
  would otherwise try to send there;
- renders its own template (`kratos_recovery_code`), not Kratos's;
- logs it in `notification_log`, keyed on an HMAC of the message under
  KRATOS_WEBHOOK_SECRET, so a retried message isn't sent twice. Neither
  the code nor the rendered mail is stored, and the code can't be
  recovered from the key without the secret, which isn't in the database;
  and
- sends it the way the app sends all mail (services/email.py).

Answers: a drop is a success, so Kratos doesn't retry it. A failed send
releases the log entry and raises `DeliveryFailed`; the router answers
502 and Kratos retries (about once a second, `courier.message_retries`
times, about 5 minutes).

**A retry during a send.** Kratos retries when its request fails or times
out, and a send can outlast that. Only a finished message (sent, or
dropped) is a duplicate. A retry that finds the message still `sending`
raises `DeliveryInProgress` (503), so Kratos keeps retrying until the
first attempt has either sent it (the retry is then a duplicate) or
failed and released it (the retry sends it). Answering such a retry 200
would have Kratos mark the message sent, and lose it if that send failed.

**A claim left behind.** An api that dies between the claim and the
result leaves the row `sending`. Once its claim is older than
`STALE_CLAIM` (2 minutes), the next retry takes it over and sends. That
is longer than any send can take: Resend's client gives up after 30 s,
and SMTP's 10 s applies to each step of the exchange. It is also well
inside Kratos's retries, so the takeover happens before Kratos gives up.
The cost is a possible second copy, if a send really did outlive
`STALE_CLAIM` and then succeed, or the api died after sending but before
recording it. That is at most one more copy per `STALE_CLAIM` while
Kratos retries; the person may get the same code twice. A failed send
only releases its own claim, never a takeover's. Through Resend the
dedup key is also the call's `Idempotency-Key`. Resend sends a key once
in 24 hours, so that second copy, and the one after a send whose answer
was lost, aren't mailed. Mailpit over SMTP has no such key.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..config import settings
from ..models import EmailSuppression, NotificationLog
from .credentials import is_placeholder_email
from .email import is_configured, send_templated


_logger = logging.getLogger("haputele.courier")


@dataclass(frozen=True)
class KratosMessage:
    template_type: str
    recipient: str
    identity_id: str | None = None
    recovery_code: str | None = None
    expires_in_minutes: int | None = None


@dataclass(frozen=True)
class _Template:
    name: str
    subject: str
    tag: str


# Kratos template types the app renders itself. Anything else is dropped
# and logged: the config sends nothing else today, and the app shouldn't
# mail what it hasn't designed.
TEMPLATES = {
    "recovery_code_valid": _Template(
        name="kratos_recovery_code", subject="Your password reset code", tag="kratos.recovery_code",
    ),
}

# notification_log.status values.
SENDING = "sending"
SENT = "sent"
PLACEHOLDER = "placeholder"
SUPPRESSED = "suppressed"
NOT_CONFIGURED = "not_configured"
UNSUPPORTED = "unsupported"
DUPLICATE = "duplicate"


# Older than any send can take, and well inside Kratos's retries
# (ory/kratos/kratos.yml `courier.message_retries`). See the module's
# docstring.
STALE_CLAIM = timedelta(minutes=2)


class DeliveryFailed(Exception):
    """The send failed; Kratos should retry the message."""


class DeliveryInProgress(Exception):
    """Another attempt is still sending the message; Kratos should retry."""


def _dedup_key(message: KratosMessage, recipient: str) -> str:
    """The message's `notification_log.dedup_key`: an HMAC-SHA256 of its
    type, recipient and code. A recovery code is new for every request, so
    the key names one message, and Kratos's retries of it find the row.

    Keyed, not a plain hash: the type and recipient sit next to the key in
    the row and a code is 6 digits, so a plain sha256 would give the code
    back after 10^6 guesses to anyone who can read the table (a backup, a
    SQL console). The key is KRATOS_WEBHOOK_SECRET, which isn't in the
    database; this path only runs when it's set (the endpoint answers 503
    otherwise). Rotating the secret only breaks dedup for messages Kratos
    is still retrying, which may then be sent twice.
    """
    secret = settings.KRATOS_WEBHOOK_SECRET
    if not secret:
        raise RuntimeError("KRATOS_WEBHOOK_SECRET is empty: refusing an unkeyed dedup hash")
    digest = hmac.new(
        secret.encode("utf-8"),
        "\x00".join([message.template_type, recipient, message.recovery_code or ""]).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"kratos.{message.template_type}:{digest}"


def _claim(db: Session, key: str, kind: str, recipient: str, status: str) -> datetime | None:
    """Insert the log row unless it's there already. Returns its claim
    time if this call inserted it, which also identifies the claim.
    Commits."""
    claimed = db.execute(
        insert(NotificationLog)
        .values(
            dedup_key=key, kind=kind, recipient=recipient, status=status,
            claimed_at=func.clock_timestamp(),
        )
        .on_conflict_do_nothing(index_elements=["dedup_key"])
        .returning(NotificationLog.claimed_at)
    ).scalar()
    db.commit()
    return claimed


def _take_over(db: Session, key: str) -> datetime | None:
    """Claim a `sending` row whose claim is older than STALE_CLAIM: no send
    lasts that long, so its attempt died. Returns the new claim time, or
    None if the row isn't one. Only one of two racing retries wins. Commits."""
    claimed = db.execute(
        update(NotificationLog)
        .where(
            NotificationLog.dedup_key == key,
            NotificationLog.status == SENDING,
            func.coalesce(NotificationLog.claimed_at, NotificationLog.sent_at)
            < func.clock_timestamp() - STALE_CLAIM,
        )
        .values(claimed_at=func.clock_timestamp())
        .returning(NotificationLog.claimed_at)
    ).scalar()
    db.commit()
    return claimed


def _suppressed(db: Session, recipient: str) -> bool:
    return db.scalar(
        select(EmailSuppression.email).where(EmailSuppression.email == recipient)
    ) is not None


def deliver(db: Session, message: KratosMessage) -> str:
    """Deliver one courier message. Returns its outcome (a
    `notification_log.status`, or `duplicate`)."""
    recipient = message.recipient.strip().lower()
    key = _dedup_key(message, recipient)
    template = TEMPLATES.get(message.template_type)
    kind = template.tag if template else f"kratos.{message.template_type}"

    drop = None
    if template is None or message.recovery_code is None:
        drop = UNSUPPORTED
    elif is_placeholder_email(recipient):
        drop = PLACEHOLDER
    elif _suppressed(db, recipient):
        drop = SUPPRESSED
    elif not is_configured():
        drop = NOT_CONFIGURED
    if drop is not None:
        _claim(db, key, kind, recipient, drop)
        log = _logger.warning if drop in (UNSUPPORTED, NOT_CONFIGURED) else _logger.info
        log("kratos %s to %s dropped: %s", message.template_type, recipient, drop)
        return drop
    assert template is not None  # no template is a drop

    claim = _claim(db, key, kind, recipient, SENDING)
    if claim is None:
        status = db.scalar(select(NotificationLog.status).where(NotificationLog.dedup_key == key))
        if status is not None and status != SENDING:
            _logger.info("kratos %s to %s already handled: not sent again", kind, recipient)
            return DUPLICATE
        claim = _take_over(db, key)
        if claim is None:
            # Still being sent, or released a moment ago: either way the
            # next retry finds out.
            _logger.info("kratos %s to %s is still being sent; Kratos will retry", kind, recipient)
            raise DeliveryInProgress
        _logger.warning(
            "kratos %s to %s: taking over a send claimed over %s ago", kind, recipient, STALE_CLAIM,
        )
    try:
        msg_id = send_templated(
            db,
            to=recipient,
            subject=template.subject,
            template=template.name,
            context={
                "code": message.recovery_code,
                "expires_minutes": message.expires_in_minutes or 15,
            },
            tags={"kind": template.tag},
            # Resend sends a key once in 24 hours: a retry after an answer
            # lost on the way back, or a takeover of a send that did go
            # out, gets the first message back instead of a second mail.
            # About 90 characters, within Resend's 256.
            idempotency_key=key,
        )
    except Exception as exc:
        db.rollback()
        # Release this attempt's claim only: a takeover may hold the row
        # now, or have sent the message already.
        db.execute(delete(NotificationLog).where(
            NotificationLog.dedup_key == key,
            NotificationLog.status == SENDING,
            NotificationLog.claimed_at == claim,
        ))
        db.commit()
        _logger.exception("kratos %s to %s failed; Kratos will retry", kind, recipient)
        raise DeliveryFailed(str(exc)) from exc
    # send_templated returns None when it suppressed every recipient itself
    # (a suppression added in the meantime). The first attempt to finish
    # records its result; a takeover's racing send finds it recorded.
    outcome = SENT if msg_id else SUPPRESSED
    db.execute(
        update(NotificationLog)
        .where(NotificationLog.dedup_key == key, NotificationLog.status == SENDING)
        .values(status=outcome, resend_msg_id=msg_id)
    )
    db.commit()
    return outcome
