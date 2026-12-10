"""The institutions registry (plan §9.4, #261).

The sys-admin creates, edits and deletes institutions, and sees how many
of an institution's accounts have linked their institution account before
requiring it (#273); admins and the sys-admin list them, to give accounts
one. The rules live in services/institutions.py.

Each provider ID in a response says whether Kratos has it configured
(`status`): read from the `oidc` nodes of a login flow, cached briefly, and
"unknown" when Kratos doesn't answer, so the list never depends on Kratos.
"""
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..deps import CurrentUser, db_dep, require_role
from ..errors import unprocessable
from ..models import Institution
from ..services import institutions
from ..services.identity import IdentityProvider, get_identity_provider
from ..services.institutions import EmailDomains, InstitutionName, InstitutionSlug, ProviderIds


router = APIRouter(prefix="/institutions", tags=["institutions"])

sysadmin_only = require_role("sys-admin")
admin_or_sysadmin = require_role("admin", "sys-admin")

# Generous: an institution has a handful of each.
MAX_DOMAINS = 50
MAX_PROVIDERS = 20


class KratosProviderOut(BaseModel):
    id: str
    # "configured": Kratos offers it at sign-in. "not_configured": Kratos
    # answered without it (not deployed yet, or a typo). "unknown": Kratos
    # didn't answer.
    status: Literal["configured", "not_configured", "unknown"]


class InstitutionOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    # Lowercased. A new account whose email is at one of them gets this
    # institution unless its creator picks another.
    emailDomains: list[str]
    # The Kratos OIDC providers that are this institution's own (D20).
    kratosProviders: list[KratosProviderOut]
    # Its accounts must sign in through one of its providers, not with a
    # password (#262 enforces it).
    ssoRequired: bool
    # The accounts that belong to it; it can't be deleted while any do.
    accountCount: int
    createdAt: datetime
    updatedAt: datetime


class InstitutionCreateIn(BaseModel):
    name: InstitutionName
    # Derived from the name when omitted.
    slug: InstitutionSlug | None = None
    emailDomains: EmailDomains = Field(default_factory=list, max_length=MAX_DOMAINS)
    kratosProviderIds: ProviderIds = Field(default_factory=list, max_length=MAX_PROVIDERS)
    ssoRequired: bool = False


class InstitutionUpdateIn(BaseModel):
    # PATCH: an omitted field is left as it is. A null slug derives it from
    # the name again; a null list clears it.
    name: InstitutionName | None = None
    slug: InstitutionSlug | None = None
    emailDomains: EmailDomains | None = Field(default=None, max_length=MAX_DOMAINS)
    kratosProviderIds: ProviderIds | None = Field(default=None, max_length=MAX_PROVIDERS)
    ssoRequired: bool | None = None


def _out(
    institution: Institution, *, configured: frozenset[str] | None, accounts: int,
) -> InstitutionOut:
    return InstitutionOut(
        id=institution.id,
        name=institution.name,
        slug=institution.slug,
        emailDomains=list(institution.email_domains),
        kratosProviders=[
            KratosProviderOut(id=p, status=institutions.provider_status(configured, p))
            for p in institution.kratos_provider_ids
        ],
        ssoRequired=institution.sso_required,
        accountCount=accounts,
        createdAt=institution.created_at,
        updatedAt=institution.updated_at,
    )


def _one(db: Session, idp: IdentityProvider, institution: Institution) -> InstitutionOut:
    configured = (
        institutions.configured_providers(idp) if institution.kratos_provider_ids else None
    )
    return _out(
        institution,
        configured=configured,
        accounts=institutions.account_counts(db).get(institution.id, 0),
    )


@router.get("", response_model=list[InstitutionOut])
def list_institutions(
    db: Session = Depends(db_dep),
    _: CurrentUser = Depends(admin_or_sysadmin),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> list[InstitutionOut]:
    """Every institution, by name. Kratos is asked only when one has a
    provider, and a Kratos that doesn't answer makes each "unknown"."""
    rows = institutions.list_all(db)
    configured = (
        institutions.configured_providers(idp)
        if any(i.kratos_provider_ids for i in rows)
        else None
    )
    counts = institutions.account_counts(db)
    return [_out(i, configured=configured, accounts=counts.get(i.id, 0)) for i in rows]


@router.post("", response_model=InstitutionOut, status_code=status.HTTP_201_CREATED)
def create_institution(
    payload: InstitutionCreateIn,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(sysadmin_only),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> InstitutionOut:
    """Add an institution. Its email domains and provider IDs mustn't be
    another institution's (422 `institution_domain_taken`,
    `institution_provider_taken`), and "SSO required" needs a provider
    (422 `institution_sso_needs_provider`)."""
    institution = institutions.create(
        db,
        name=payload.name,
        slug=payload.slug,
        email_domains=payload.emailDomains,
        kratos_provider_ids=payload.kratosProviderIds,
        sso_required=payload.ssoRequired,
        actor=user.username,
    )
    return _one(db, idp, institution)


@router.patch("/{institution_id}", response_model=InstitutionOut)
def update_institution(
    institution_id: uuid.UUID,
    payload: InstitutionUpdateIn,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(sysadmin_only),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> InstitutionOut:
    """Change an institution, under the same rules as creating one.
    Changing its email domains doesn't move existing accounts."""
    fields = payload.model_dump(exclude_unset=True)
    if "name" in fields and payload.name is None:
        raise unprocessable("institution_name_required")
    changes: dict = {}
    if "name" in fields:
        changes["name"] = payload.name
    if "slug" in fields:
        changes["slug"] = payload.slug
    if "emailDomains" in fields:
        changes["email_domains"] = payload.emailDomains or []
    if "kratosProviderIds" in fields:
        changes["kratos_provider_ids"] = payload.kratosProviderIds or []
    if payload.ssoRequired is not None:
        changes["sso_required"] = payload.ssoRequired
    institution = institutions.update(db, institution_id, changes, actor=user.username)
    return _one(db, idp, institution)


class InstitutionReadinessOut(BaseModel):
    """How many of an institution's accounts have linked their institution
    account (#273), by the rule the sign-in check uses (plan §9.3; each
    count as `InstitutionSignInOut`'s states), so the sys-admin knows who
    can still sign in once "Require sign-in with the institution" is on.
    linked + notLinked + needsReset + unknown == checked <= people, and
    people + notCounted is its `accountCount`."""
    # Its accounts that can sign in.
    people: int
    # How many were looked up: all of them, or the first 1000 by username.
    checked: int
    # Can sign in with the institution.
    linked: int
    # Will need to link before they can sign in (they can do it themselves).
    notLinked: int
    # Can't sign in with the institution until an admin resets it.
    needsReset: int
    # Looked up, but Kratos didn't answer.
    unknown: int
    # Its other accounts: disabled, a doctor deactivated or rejected, or
    # not set up yet. They can't sign in either way, so aren't counted.
    notCounted: int
    # Some weren't checked, or Kratos didn't answer for some.
    partial: bool


@router.get("/{institution_id}/readiness", response_model=InstitutionReadinessOut)
def institution_readiness(
    institution_id: uuid.UUID,
    db: Session = Depends(db_dep),
    _: CurrentUser = Depends(sysadmin_only),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> InstitutionReadinessOut:
    """Who at the institution has linked their institution account, for
    turning "SSO required" on. Asks Kratos about everyone who can sign in
    (a call per hundred, at most 1000 people), so the screen asks only
    when the sys-admin is about to turn it on. 404 `institution_not_found`."""
    found = institutions.readiness(db, idp, institution_id)
    return InstitutionReadinessOut(
        people=found.people,
        checked=found.checked,
        linked=found.linked,
        notLinked=found.not_linked,
        needsReset=found.needs_reset,
        unknown=found.unknown,
        notCounted=found.not_counted,
        partial=found.partial,
    )


@router.delete("/{institution_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_institution(
    institution_id: uuid.UUID,
    db: Session = Depends(db_dep),
    user: CurrentUser = Depends(sysadmin_only),
) -> Response:
    """Delete an institution no account belongs to; 409
    `institution_in_use` otherwise. Move its accounts to another
    institution, or to none, first."""
    institutions.delete(db, institution_id, actor=user.username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
