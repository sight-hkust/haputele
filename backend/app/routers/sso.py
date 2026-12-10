"""Which institution to sign in with (plan §9.4, #262).

The login page asks these before anyone is signed in, so neither needs a
session:

    GET /auth/sso/discover?domain= → the institution for an email's domain
    GET /auth/sso/institutions     → every institution to choose from

Both offer only institutions with a provider Kratos has configured, each
with the first such provider: the page submits it to Kratos's login flow
(`method=oidc`). Discovery is sent only the part of the email after its
`@`, never the address, so no address reaches a URL or a log, and its
answer can't say whether anyone has an account. The rules are in
services/institutions.py; the callback enforces "SSO required"
(routers/auth.py).
"""
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..deps import db_dep
from ..services import institutions
from ..services.identity import IdentityProvider, get_identity_provider


router = APIRouter(prefix="/auth/sso", tags=["auth"])


class SsoInstitutionRef(BaseModel):
    name: str
    # Stable and url-safe: /login?error=sso_required names it.
    slug: str


class SsoDiscoveryOut(BaseModel):
    # None: sign in with email and password.
    institution: SsoInstitutionRef | None
    # The Kratos provider to submit with `method=oidc`; None without an
    # institution.
    providerId: str | None = None


class SsoInstitutionOut(BaseModel):
    name: str
    slug: str
    providerId: str


@router.get("/discover", response_model=SsoDiscoveryOut)
def discover(
    response: Response,
    domain: str = Query(..., min_length=1, max_length=institutions.MAX_DOMAIN_LEN + 1),
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> SsoDiscoveryOut:
    """The institution whose email domains include `domain` (an email's,
    after its `@`) and whose provider Kratos offers, or none. 422
    `domain_invalid` for something an email's domain can't be."""
    # Which domain was asked about is nobody else's business: keep it out
    # of shared computers' caches.
    response.headers["Cache-Control"] = "no-store"
    choice = institutions.discover(db, idp, domain)
    if choice is None:
        return SsoDiscoveryOut(institution=None)
    return SsoDiscoveryOut(
        institution=SsoInstitutionRef(name=choice.name, slug=choice.slug),
        providerId=choice.provider_id,
    )


@router.get("/institutions", response_model=list[SsoInstitutionOut])
def list_sign_in_institutions(
    db: Session = Depends(db_dep),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> list[SsoInstitutionOut]:
    """Every institution someone can sign in with, by name: the login
    page's list for when the email doesn't find one."""
    return [
        SsoInstitutionOut(name=c.name, slug=c.slug, providerId=c.provider_id)
        for c in institutions.sign_in_choices(db, idp)
    ]
