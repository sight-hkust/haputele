"""Kratos's mail, delivered by the app (#222, plan §3.5, D24, D25).

Kratos's HTTP courier posts each message to `POST /internal/kratos/courier`
on the internal listener (the body is ory/kratos/courier.jsonnet). The app
drops placeholder and suppressed addresses, renders its own template, logs
the message in notification_log and sends it as it sends all mail: through
Resend, or in dev over SMTP to Mailpit. Nothing here reaches a real mail
service: `send_templated` is replaced, or smtplib is.

notification_log keeps neither the code nor the mail: its dedup key is an
HMAC under KRATOS_WEBHOOK_SECRET, so a 6-digit code can't be brute-forced
back out of a row.
"""
import hashlib
import hmac
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.config import settings
from app.database import SessionLocal
from app.models import EmailSuppression, NotificationLog
from app.services import courier
from tests.kratos_support import (  # noqa: F401  (fixtures)
    HEADERS,
    internal_client,
    kratos_secret,
)


IDENTITY = "4a3c2b9e-5d61-4d1f-9a43-2d0f6b8e1c77"


@pytest.fixture(autouse=True)
def _clean_log():
    db = SessionLocal()
    try:
        db.execute(text("DELETE FROM notification_log WHERE kind LIKE 'kratos.%'"))
        db.execute(text("DELETE FROM email_suppressions"))
        db.commit()
    finally:
        db.close()


@pytest.fixture
def sent(monkeypatch, email_env):
    """Every send the courier makes, with Resend configured but replaced."""
    calls = []

    def fake(db, **kwargs):
        calls.append(kwargs)
        return f"fake-msg-{len(calls)}"

    monkeypatch.setattr("app.services.courier.send_templated", fake)
    return calls


def _message(recipient="nimal@clinic.example", code="482913", **extra):
    return {
        "template_type": "recovery_code_valid",
        "recipient": recipient,
        "identity_id": IDENTITY,
        "recovery_code": code,
        "expires_in_minutes": 15,
        **extra,
    }


def _post(client, body, headers=HEADERS):
    return client.post("/internal/kratos/courier", json=body, headers=headers)


def _log() -> list[NotificationLog]:
    db = SessionLocal()
    try:
        rows = list(db.scalars(
            select(NotificationLog).where(NotificationLog.kind.like("kratos.%")).order_by(NotificationLog.id)
        ).all())
        for row in rows:
            db.expunge(row)
        return rows
    finally:
        db.close()


# ── the secret ───────────────────────────────────────────────────────


@pytest.mark.parametrize("headers", [{}, {"X-Kratos-Webhook-Secret": "nope"}])
def test_a_message_without_the_secret_is_refused(internal_client, sent, headers):
    r = _post(internal_client, _message(), headers=headers)
    assert r.status_code == 401
    assert sent == []
    assert _log() == []


# ── delivering a recovery code ───────────────────────────────────────


def test_a_recovery_code_is_rendered_by_the_app_and_sent(internal_client, sent):
    r = _post(internal_client, _message("Nimal@Clinic.Example"))
    assert r.status_code == 200, r.text
    assert r.json() == {"outcome": "sent"}

    [call] = sent
    assert call["to"] == "nimal@clinic.example"
    assert call["template"] == "kratos_recovery_code"
    assert call["subject"] == "Your password reset code"
    assert call["context"] == {"code": "482913", "expires_minutes": 15}
    assert call["tags"] == {"kind": "kratos.recovery_code"}

    [row] = _log()
    assert row.kind == "kratos.recovery_code"
    assert row.recipient == "nimal@clinic.example"
    assert row.status == "sent"
    assert row.resend_msg_id == "fake-msg-1"
    # The code itself is never stored.
    assert "482913" not in row.dedup_key


# ── the dedup key can't give the code back ───────────────────────────


def _digest(secret: str | None, recipient: str, code: str) -> str:
    """sha256 of the message, plain (secret None) or as an HMAC."""
    msg = "\x00".join(["recovery_code_valid", recipient, code]).encode()
    if secret is None:
        return hashlib.sha256(msg).hexdigest()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def test_the_dedup_key_is_keyed_so_the_code_cant_be_brute_forced(internal_client, sent):
    _post(internal_client, _message("nimal@clinic.example", code="482913"))
    [row] = _log()
    digest = row.dedup_key.split(":", 1)[1]
    # A plain hash of a 6-digit code next to its recipient falls to 10^6
    # guesses; the stored key is an HMAC under a secret that isn't in the
    # database.
    assert digest != _digest(None, "nimal@clinic.example", "482913")
    assert digest == _digest(settings.KRATOS_WEBHOOK_SECRET, "nimal@clinic.example", "482913")
    assert "482913" not in row.dedup_key


def test_the_same_message_under_another_secret_has_another_key(monkeypatch):
    message = courier.KratosMessage(
        template_type="recovery_code_valid", recipient="nimal@clinic.example", recovery_code="482913",
    )
    monkeypatch.setattr(settings, "KRATOS_WEBHOOK_SECRET", "secret-one")
    one = courier._dedup_key(message, "nimal@clinic.example")
    monkeypatch.setattr(settings, "KRATOS_WEBHOOK_SECRET", "secret-two")
    two = courier._dedup_key(message, "nimal@clinic.example")
    assert one != two
    assert one.startswith("kratos.recovery_code_valid:")
    assert two.startswith("kratos.recovery_code_valid:")


def test_rotating_the_secret_only_breaks_dedup_for_retries_in_flight(internal_client, sent, monkeypatch):
    assert _post(internal_client, _message()).json() == {"outcome": "sent"}
    monkeypatch.setattr(settings, "KRATOS_WEBHOOK_SECRET", "rotated-secret")
    r = _post(internal_client, _message(), headers={"X-Kratos-Webhook-Secret": "rotated-secret"})
    # The retry no longer finds its row, so it goes out a second time.
    assert r.json() == {"outcome": "sent"}
    assert len(sent) == 2


def test_there_is_no_unkeyed_fallback(monkeypatch):
    monkeypatch.setattr(settings, "KRATOS_WEBHOOK_SECRET", "")
    message = courier.KratosMessage(
        template_type="recovery_code_valid", recipient="a@clinic.example", recovery_code="111111",
    )
    with pytest.raises(RuntimeError):
        courier._dedup_key(message, "a@clinic.example")


def test_the_template_renders_the_code_and_its_lifetime():
    from app.services.email import render

    html, txt = render("kratos_recovery_code", code="482913", expires_minutes=15)
    for body in (html, txt):
        assert "482913" in body
        assert "15 minutes" in body


def test_kratos_retrying_a_sent_message_doesnt_send_it_twice(internal_client, sent):
    assert _post(internal_client, _message()).json() == {"outcome": "sent"}
    r = _post(internal_client, _message())
    assert r.status_code == 200
    assert r.json() == {"outcome": "duplicate"}
    assert len(sent) == 1
    assert len(_log()) == 1


def test_a_new_code_for_the_same_address_is_a_new_message(internal_client, sent):
    _post(internal_client, _message(code="111111"))
    _post(internal_client, _message(code="222222"))
    assert [c["context"]["code"] for c in sent] == ["111111", "222222"]
    assert len(_log()) == 2


def test_extra_fields_from_kratos_are_ignored(internal_client, sent):
    r = _post(internal_client, _message(subject="Kratos's subject", body="Kratos's body"))
    assert r.json() == {"outcome": "sent"}
    assert sent[0]["subject"] == "Your password reset code"


# ── what is never mailed ─────────────────────────────────────────────


def test_a_placeholder_address_is_never_mailed(internal_client, sent):
    # Kratos still posts for a placeholder address it knows [verified-live].
    r = _post(internal_client, _message(f"nimal@{settings.PLACEHOLDER_EMAIL_DOMAIN}"))
    assert r.status_code == 200
    assert r.json() == {"outcome": "placeholder"}
    assert sent == []
    [row] = _log()
    assert row.status == "placeholder"
    assert row.resend_msg_id is None


def test_a_suppressed_address_is_never_mailed(internal_client, sent):
    db = SessionLocal()
    db.add(EmailSuppression(email="bounced@clinic.example", reason="email.bounced"))
    db.commit()
    db.close()

    r = _post(internal_client, _message("Bounced@clinic.example"))
    assert r.json() == {"outcome": "suppressed"}
    assert sent == []
    assert _log()[0].status == "suppressed"


def test_a_template_the_app_hasnt_designed_is_dropped(internal_client, sent):
    r = _post(internal_client, _message(template_type="verification_code_valid"))
    assert r.status_code == 200
    assert r.json() == {"outcome": "unsupported"}
    assert sent == []
    assert _log()[0].kind == "kratos.verification_code_valid"


def test_with_no_mail_configured_the_message_is_dropped_not_retried(
    internal_client, monkeypatch,
):
    monkeypatch.setattr(settings, "RESEND_API_KEY", "")
    monkeypatch.setattr(settings, "SMTP_URL", "")
    r = _post(internal_client, _message())
    assert r.status_code == 200
    assert r.json() == {"outcome": "not_configured"}
    assert _log()[0].status == "not_configured"


# ── failures ─────────────────────────────────────────────────────────


def test_a_failed_send_is_a_502_and_kratos_retry_sends_it(internal_client, monkeypatch, email_env):
    attempts = []

    def flaky(db, **kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            raise RuntimeError("resend is down")
        return "fake-msg-ok"

    monkeypatch.setattr("app.services.courier.send_templated", flaky)

    r = _post(internal_client, _message())
    assert r.status_code == 502
    assert r.json()["detail"]["error"] == "mail_delivery_failed"
    # The claim is released, so the retry isn't taken for a duplicate.
    assert _log() == []

    r = _post(internal_client, _message())
    assert r.json() == {"outcome": "sent"}
    assert len(attempts) == 2
    assert _log()[0].resend_msg_id == "fake-msg-ok"


def test_resend_gets_the_dedup_key_so_a_lost_answer_isnt_mailed_twice(
    internal_client, monkeypatch, email_env,
):
    # Resend took the first send, but its answer was lost. Kratos's retry
    # carries the same Idempotency-Key, and Resend answers with the first
    # message rather than sending another (keys live 24 h, up to 256
    # characters).
    options = []

    def resend_send(params, opts=None):
        options.append(opts)
        if len(options) == 1:
            raise TimeoutError("read timed out (fake)")
        return {"id": "re-msg-1"}

    monkeypatch.setattr("resend.Emails.send", resend_send)

    assert _post(internal_client, _message()).status_code == 502
    assert _post(internal_client, _message()).json() == {"outcome": "sent"}

    [row] = _log()
    assert options == [{"idempotency_key": row.dedup_key}] * 2
    assert 1 <= len(row.dedup_key) <= 256


# ── a retry while a send is still going ──────────────────────────────
# Kratos retries when its request fails or times out, which a slow send
# can outlast (SMTP's timeout is 10 s, Resend's 30 s). Only a finished
# message is a duplicate: a retry during a send is told to retry, and a
# claim older than any send can take (courier.STALE_CLAIM) is taken over.


def _age_claims(seconds: float) -> None:
    db = SessionLocal()
    try:
        db.execute(text(
            "UPDATE notification_log SET claimed_at = claimed_at - make_interval(secs => :s) "
            "WHERE kind LIKE 'kratos.%'"
        ), {"s": seconds})
        db.commit()
    finally:
        db.close()


def _stuck_claim(seconds_ago: float) -> None:
    """A `sending` row, as an api that died mid-send leaves it."""
    message = courier.KratosMessage(**_message())
    db = SessionLocal()
    try:
        db.add(NotificationLog(
            dedup_key=courier._dedup_key(message, message.recipient),
            kind="kratos.recovery_code", recipient=message.recipient, status="sending",
            claimed_at=datetime.now(timezone.utc) - timedelta(seconds=seconds_ago),
        ))
        db.commit()
    finally:
        db.close()


def test_a_retry_during_a_slow_send_is_told_to_retry(internal_client, monkeypatch, email_env):
    retries = []

    def slow(db, **kwargs):
        # Kratos's request timed out; its retry arrives mid-send.
        retries.append(_post(internal_client, _message()))
        return "fake-msg-1"

    monkeypatch.setattr("app.services.courier.send_templated", slow)

    assert _post(internal_client, _message()).json() == {"outcome": "sent"}
    [retry] = retries
    assert retry.status_code == 503
    assert retry.json()["detail"]["error"] == "mail_delivery_in_progress"
    # Once it's sent, a retry is a duplicate.
    assert _post(internal_client, _message()).json() == {"outcome": "duplicate"}


def test_a_retry_during_a_send_that_then_fails_gets_it_sent(internal_client, monkeypatch, email_env):
    attempts, retries = [], []

    def first_fails_slowly(db, **kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            retries.append(_post(internal_client, _message()))
            raise RuntimeError("smtp timed out")
        return "fake-msg-ok"

    monkeypatch.setattr("app.services.courier.send_templated", first_fails_slowly)

    assert _post(internal_client, _message()).status_code == 502
    # Had the retry been answered 200, Kratos would have stopped there and
    # the code would never have gone out.
    assert retries[0].status_code == 503
    assert _post(internal_client, _message()).json() == {"outcome": "sent"}
    assert len(attempts) == 2


def test_a_recent_claim_is_left_to_its_send(internal_client, sent):
    _stuck_claim(seconds_ago=5)
    r = _post(internal_client, _message())
    assert r.status_code == 503
    assert sent == []


def test_a_claim_older_than_any_send_is_taken_over(internal_client, sent):
    # The api died between the claim and recording the send.
    _stuck_claim(seconds_ago=courier.STALE_CLAIM.total_seconds() + 5)

    assert _post(internal_client, _message()).json() == {"outcome": "sent"}
    assert len(sent) == 1
    [row] = _log()
    assert row.status == "sent" and row.resend_msg_id == "fake-msg-1"
    assert _post(internal_client, _message()).json() == {"outcome": "duplicate"}


def test_a_send_overtaken_by_a_takeover_doesnt_release_it_when_it_fails(
    internal_client, monkeypatch, email_env,
):
    attempts, retries = [], []

    def first_stalls(db, **kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            # Stalled past STALE_CLAIM: a retry takes over and sends.
            _age_claims(courier.STALE_CLAIM.total_seconds() + 5)
            retries.append(_post(internal_client, _message()))
            raise RuntimeError("resend timed out")
        return f"fake-msg-{len(attempts)}"

    monkeypatch.setattr("app.services.courier.send_templated", first_stalls)

    assert _post(internal_client, _message()).status_code == 502
    assert retries[0].json() == {"outcome": "sent"}
    [row] = _log()
    assert row.status == "sent" and row.resend_msg_id == "fake-msg-2"
    assert _post(internal_client, _message()).json() == {"outcome": "duplicate"}
    assert len(attempts) == 2


@pytest.mark.parametrize("body", [
    {"template_type": "recovery_code_valid"},
    {"recipient": "a@clinic.example"},
])
def test_a_malformed_message_is_a_422(internal_client, sent, body):
    r = _post(internal_client, body)
    assert r.status_code == 422
    assert sent == []


# ── the dev transport: SMTP to Mailpit ───────────────────────────────


class _FakeSMTP:
    sent: list = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_message(self, msg):
        _FakeSMTP.sent.append((self.host, self.port, msg))


@pytest.fixture
def smtp(monkeypatch):
    _FakeSMTP.sent = []
    monkeypatch.setattr(settings, "RESEND_API_KEY", "")
    monkeypatch.setattr(settings, "RESEND_FROM", "")
    monkeypatch.setattr(settings, "SMTP_URL", "smtp://mailpit:1025")
    monkeypatch.setattr("app.services.email.smtplib.SMTP", _FakeSMTP)
    return _FakeSMTP.sent


def test_without_resend_mail_goes_over_smtp_to_mailpit(internal_client, smtp):
    r = _post(internal_client, _message())
    assert r.json() == {"outcome": "sent"}

    [(host, port, msg)] = smtp
    assert (host, port) == ("mailpit", 1025)
    assert msg["To"] == "nimal@clinic.example"
    assert msg["Subject"] == "Your password reset code"
    assert "haputele.local" in msg["From"]
    text_part = msg.get_body(preferencelist=("plain",)).get_content()
    html_part = msg.get_body(preferencelist=("html",)).get_content()
    assert "482913" in text_part and "482913" in html_part
    assert _log()[0].resend_msg_id == msg["Message-ID"]


def test_smtp_never_sends_to_a_placeholder(internal_client, smtp):
    _post(internal_client, _message(f"x@{settings.PLACEHOLDER_EMAIL_DOMAIN}"))
    assert smtp == []


def test_smtp_cant_schedule(smtp):
    from datetime import datetime, timedelta, timezone

    from fastapi import HTTPException

    from app.services.email import send_email

    db = SessionLocal()
    try:
        with pytest.raises(HTTPException) as exc:
            send_email(
                db, to="a@clinic.example", subject="s", html="<p>h</p>",
                scheduled_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        assert exc.value.status_code == 422
    finally:
        db.close()
    assert smtp == []


def test_a_malformed_smtp_url_fails_the_send(internal_client, smtp, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_URL", "mailpit:1025")
    r = _post(internal_client, _message())
    assert r.status_code == 502
    assert smtp == []
