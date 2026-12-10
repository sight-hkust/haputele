"""What a browser's Kratos session alone can ask of the app (plan §3.6, §8.5).

Account security and recovery are Kratos's pages, reached with a Kratos
session and often no app session: after a setup or recovery code, or a
password sign-in the callback refused with `sso_link_needed` (#263). The
browser can't ask Kratos whose session it holds, or end it, in production:
Kratos's `whoami` and logout endpoints stay off Caddy's public allowlist.
These routes do it on the browser's behalf, with the one credential that
proves the session is this browser's: its cookie, which Kratos checks.

    POST /auth/kratos/sign-out    → end that session
    GET  /auth/kratos/institution → that session's account's institution

**Signing out.** Kratos won't start a password recovery while any Kratos
session is alive in the browser. On a clinic computer that's usually the
last person's, so `/recovery` offers to end it. The route ends only the
session the cookie names, never the identity's other sessions, and says
nothing about whose it was. The audit trail records that a session was
ended, with the request's IP and id, but not whose (plan §8.7).

**The institution** (#263). Kratos's settings flow offers to link every
provider it has; Account security offers only the account's institution's.
The account is the one whose identity Kratos says the cookie's session
belongs to, never one the request names, so nobody can learn another
account's institution. Not the settings flow's identity either: the page
would have to send it, and anyone could send any.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import db_dep
from ..errors import forbidden, unauthorized
from ..models import Account, Institution
from ..services import auth_events
from ..services.first_run import SYSADMIN_ROLE
from ..services.identity import SESSION_COOKIE, IdentityProvider, get_identity_provider

router = APIRouter(prefix="/auth/kratos", tags=["auth"])
_logger = logging.getLogger("haputele.kratos_session")


class KratosSessionInstitution(BaseModel):
    name: str
    # The login page's name for it (`/login?institution=`).
    slug: str
    # The institution's Kratos providers. Account security offers to link
    # or unlink only these, of the ones the settings flow lists.
    providerIds: list[str]
    # Its accounts sign in only with it: unlinking is for an admin
    # ("Reset institution sign-in").
    ssoRequired: bool


class KratosSessionInstitutionOut(BaseModel):
    # None: the account belongs to no institution (or there's no account).
    institution: KratosSessionInstitution | None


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


@router.get(
    "/institution",
    response_model=KratosSessionInstitutionOut,
    dependencies=[Depends(_from_our_pages)],
)
def kratos_session_institution(
    request: Request,
    response: Response,
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> KratosSessionInstitutionOut:
    """The institution of the account whose Kratos session this browser's
    cookie names, for Account security's "Link <institution>" (#263).

    401 `no_kratos_session` without a live one. `{institution: null}` for
    an account in none, the sys-admin's, or an identity with no account.
    503 `identity_unavailable` if Kratos didn't answer.
    """
    # Whose institution it is is nobody else's business: keep it out of
    # shared computers' caches.
    response.headers["Cache-Control"] = "no-store"
    cookie = request.cookies.get(SESSION_COOKIE)
    identity_id = idp.session_identity(cookie) if cookie else None
    if identity_id is None:
        raise unauthorized("no_kratos_session")
    account = db.scalar(select(Account).where(Account.kratos_identity_id == identity_id))
    institution = (
        db.get(Institution, account.institution_id)
        if account is not None and account.institution_id is not None
        and account.role != SYSADMIN_ROLE
        else None
    )
    if institution is None:
        return KratosSessionInstitutionOut(institution=None)
    return KratosSessionInstitutionOut(institution=KratosSessionInstitution(
        name=institution.name,
        slug=institution.slug,
        providerIds=list(institution.kratos_provider_ids),
        ssoRequired=institution.sso_required,
    ))
