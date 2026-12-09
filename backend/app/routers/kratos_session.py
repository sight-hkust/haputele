"""Ending the Kratos session a shared computer still holds (plan §3.6, §8.5).

Kratos won't start a password recovery while any Kratos session is alive in
the browser. On a clinic computer that's usually the last person's, so
`/recovery` offers to end it. The browser can't do that itself in
production: Kratos's `whoami` and logout endpoints stay off Caddy's public
allowlist. This route does it on the browser's behalf, with the one
credential that proves the session is this browser's: its cookie.

It ends only the session that cookie names, never the identity's other
sessions, and says nothing about whose it was. The audit trail records
that a session was ended, with the request's IP and id, but not whose
(plan §8.7).
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import db_dep
from ..errors import forbidden
from ..services import auth_events
from ..services.identity import SESSION_COOKIE, IdentityProvider, get_identity_provider

router = APIRouter(prefix="/auth/kratos", tags=["auth"])
_logger = logging.getLogger("haputele.kratos_session")


def _from_our_pages(request: Request) -> None:
    """Refuse a cross-site request.

    The app's double-submit check needs a `csrf_token` cookie, which only an
    app sign-in mints; someone at a shared computer may have none. So this
    relies on what the browser itself reports: `Sec-Fetch-Site` says where
    the request came from, and `Origin` when the API is reached across
    origins (CORS_ALLOW_ORIGINS). Kratos's cookie is `SameSite=Lax` too, so
    a cross-site POST wouldn't carry it anyway.
    """
    site = request.headers.get("sec-fetch-site")
    if site in (None, "same-origin", "none"):
        return
    allowed = {o.strip() for o in settings.CORS_ALLOW_ORIGINS.split(",") if o.strip()}
    if request.headers.get("origin") in allowed:
        return
    raise forbidden("csrf_failed")


@router.post(
    "/sign-out",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(_from_our_pages)],
)
def end_kratos_session(
    request: Request,
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> Response:
    """End the Kratos session this browser's cookie names, if any.

    204 whether or not there was one. 503 `identity_unavailable` if Kratos
    didn't answer; the browser can retry.
    """
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie and idp.end_browser_session(cookie):
        _logger.info("ended a Kratos browser session at the browser's request")
        auth_events.record(db, auth_events.KRATOS_SESSION_ENDED, actor=auth_events.ACTOR_BROWSER)
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
