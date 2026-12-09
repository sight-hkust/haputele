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
502 and Kratos retries (once a second, `courier.message_retries` times).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass

from sqlalchemy import delete, select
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


class DeliveryFailed(Exception):
    """The send failed; Kratos should retry the message."""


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


def _claim(db: Session, key: str, kind: str, recipient: str, status: str) -> bool:
    """Insert the log row unless it's there already. Commits."""
    claimed = db.execute(
        insert(NotificationLog)
        .values(dedup_key=key, kind=kind, recipient=recipient, status=status)
        .on_conflict_do_nothing(index_elements=["dedup_key"])
        .returning(NotificationLog.id)
    ).first()
    db.commit()
    return claimed is not None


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

    if not _claim(db, key, kind, recipient, SENDING):
        _logger.info("kratos %s to %s already handled: not sent again", kind, recipient)
        return DUPLICATE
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
        )
    except Exception as exc:
        db.rollback()
        db.execute(delete(NotificationLog).where(NotificationLog.dedup_key == key))
        db.commit()
        _logger.exception("kratos %s to %s failed; Kratos will retry", kind, recipient)
        raise DeliveryFailed(str(exc)) from exc
    row = db.scalar(select(NotificationLog).where(NotificationLog.dedup_key == key))
    if row is not None:
        # send_templated returns None when it suppressed every recipient
        # itself (a suppression added in the meantime).
        row.status = SENT if msg_id else SUPPRESSED
        row.resend_msg_id = msg_id
        db.commit()
    return SENT if msg_id else SUPPRESSED
