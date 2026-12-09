"""Kratos's calls into the app (plan §2.7, §3.5, §5.2(q)).

Mounted only on the internal listener (`app.internal`, port 8001), which
Caddy never routes: the public app on port 8000 has no `/internal` routes,
so no proxy rule in front of `/api/*` can reach these by mistake.

- `POST /internal/kratos/events`: Kratos's asynchronous webhook after a
  password change in the settings flow (`password_changed`) and after a
  recovery (`recovered`), both after its `revoke_active_sessions` hook. The
  app ends the account's sessions and, once a password has been chosen,
  its "awaiting setup" (services/kratos_events.py).
- `POST /internal/kratos/courier`: Kratos's HTTP courier, handing over
  recovery mail for the app to deliver (services/courier.py).

Both require `X-Kratos-Webhook-Secret`, compared in constant time with
KRATOS_WEBHOOK_SECRET. With no secret configured every call is refused.
"""
from __future__ import annotations

import hmac
import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import db_dep
from ..errors import http_error, unauthorized
from ..services import courier, kratos_events
from ..services.identity import IdentityProvider, get_identity_provider


_logger = logging.getLogger("haputele.internal_hooks")

SECRET_HEADER = "X-Kratos-Webhook-Secret"

router = APIRouter(prefix="/internal/kratos", tags=["internal"])


def require_kratos_secret(
    secret: str | None = Header(default=None, alias=SECRET_HEADER),
) -> None:
    expected = settings.KRATOS_WEBHOOK_SECRET
    if not expected:
        _logger.error("Kratos called the app but KRATOS_WEBHOOK_SECRET is empty: refused")
        raise http_error(503, "kratos_webhook_not_configured")
    # Constant time, over bytes: compare_digest refuses non-ASCII str.
    if secret is None or not hmac.compare_digest(
        secret.encode("utf-8"), expected.encode("utf-8"),
    ):
        _logger.warning("Kratos call with a missing or wrong secret: refused")
        raise unauthorized("invalid_webhook_secret")


class KratosEventIn(BaseModel):
    """The webhook's JsonNet body (ory/kratos/kratos.yml)."""
    model_config = ConfigDict(extra="ignore")

    event: Literal["password_changed", "recovered"]
    identity_id: uuid.UUID


class KratosEventOut(BaseModel):
    outcome: Literal["applied", "unknown_identity", "no_account"]


@router.post(
    "/events", response_model=KratosEventOut, dependencies=[Depends(require_kratos_secret)],
)
def kratos_event(
    payload: KratosEventIn,
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> KratosEventOut:
    """A password change or a recovery in Kratos. Idempotent: a repeat ends
    the account's sessions again and changes nothing else. A Kratos outage
    while re-reading the identity is a 503, and Kratos retries."""
    return KratosEventOut(
        outcome=kratos_events.handle(db, idp, payload.event, payload.identity_id),
    )


class CourierMessageIn(BaseModel):
    """The courier's JsonNet body (ory/kratos/courier.jsonnet): only what the
    app needs, not Kratos's rendered mail or the user's request headers."""
    model_config = ConfigDict(extra="ignore")

    template_type: str
    recipient: str
    identity_id: str | None = None
    recovery_code: str | None = None
    expires_in_minutes: int | None = None


class CourierOut(BaseModel):
    outcome: str


@router.post(
    "/courier", response_model=CourierOut, dependencies=[Depends(require_kratos_secret)],
)
def kratos_courier(payload: CourierMessageIn, db: Session = Depends(db_dep)) -> CourierOut:
    """Deliver one of Kratos's messages. A message that isn't sent on
    purpose (a placeholder or suppressed address) is still a 200, so
    Kratos doesn't retry it; a failed send is a 502, and it does. So is a
    message another attempt is still sending, a 503: Kratos retries until
    that attempt has finished one way or the other."""
    try:
        outcome = courier.deliver(db, courier.KratosMessage(**payload.model_dump()))
    except courier.DeliveryFailed:
        raise http_error(502, "mail_delivery_failed")
    except courier.DeliveryInProgress:
        raise http_error(503, "mail_delivery_in_progress")
    return CourierOut(outcome=outcome)
