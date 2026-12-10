"""The institutions registry (plan §9, #261).

An institution is an organisation whose staff may sign in through its own
OIDC provider, configured in Kratos (§9.1). The app keeps which accounts
belong to it, which email domains are its own, which Kratos providers are
its own, and whether its accounts must use one of them (`sso_required`,
enforced at sign-in by #262).

The rules, stated once here:
- an email domain belongs to one institution at most, so a new account's
  email picks at most one (`institution_for_email`);
- a Kratos provider belongs to one institution at most (D20): with "SSO
  required", a sign-in through another institution's provider mustn't count;
- "SSO required" needs at least one provider to sign in with;
- an institution that accounts belong to can't be deleted;
- the sys-admin belongs to none: its password is the way back in when an
  institution's sign-in fails, and "SSO required" (#262) mustn't take it.

Neither "one institution at most" is a unique index (the values are in
arrays), so every write takes `INSTITUTIONS_LOCK_KEY` for its transaction
and checks under it. Institutions change rarely and only by the sys-admin.
An account write locks the institution it names instead (FOR KEY SHARE,
`for_account`, `institution_for_email`), so the institution can't be
deleted under it; edits to the institution don't wait for it.

Kratos's providers are static config, so whether each of an institution's
provider IDs is configured is read from Kratos (`configured_providers`),
cached briefly, and reported as unknown when Kratos doesn't answer.

Changes are recorded in `auth_events`: they decide how an institution's
accounts may sign in.

Signing in (#262): the login page asks which institution an email's domain
belongs to (`discover`) or lists them (`sign_in_choices`), offering only
providers Kratos has. The callback accepts an account's first institution
link, and refuses an account whose institution requires SSO unless the
sign-in came through links it accepted (`check_sign_in`); an admin can
reset them (`reset_sign_in`), and moving an account to another
institution resets them too (`set_account_institution`). Turning "SSO
required" on, or moving an account into an institution that requires it,
ends the sessions concerned, so they sign in again.

Linking (#263): the person links their institution account from Account
security, in Kratos's settings flow, which offers every provider Kratos has;
the page offers only their institution's (`GET /auth/kratos/institution`).

Who has linked (#273): `link_state` is the one rule for how the links an
identity holds stand against its accepted ones. The callback refuses by it,
and the account panels (`sign_in_state`) and the institution's readiness
before "SSO required" is turned on (`readiness`) show it.
"""
from __future__ import annotations

import logging
import re
import time
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from threading import Lock
from typing import Annotated, Any, Final, Literal

from email_validator import EmailNotValidError, validate_email
from pydantic import AfterValidator
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..errors import conflict, not_found, unprocessable
from ..models import Account, Doctor, Institution
from ..schemas import InstitutionRef
from . import auth_events
from .first_run import SYSADMIN_ROLE
from .identity import IdentityError, IdentityProvider
from .sessions import revoke_sessions


_logger = logging.getLogger("haputele.institutions")

# One institution write at a time (see the module docstring).
INSTITUTIONS_LOCK_KEY = 261_000_001

MAX_NAME_LEN = 200
MAX_SLUG_LEN = 64
# A domain name's limit (RFC 1035).
MAX_DOMAIN_LEN = 253
MAX_PROVIDER_ID_LEN = 64

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_NOT_SLUG = re.compile(r"[^a-z0-9]+")
# A Kratos provider ID as the deployment's kratos.yml template accepts one
# (#264): lowercase letters and digits, with hyphens between them. It is in
# the callback URL, `/self-service/methods/oidc/callback/<id>`, and in
# secrets.yaml's dotted keys.
_PROVIDER_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

ProviderStatus = Literal["configured", "not_configured", "unknown"]


# ── field rules ──────────────────────────────────────────────────────
# Annotated types, like NewEmail: a rule on the field's type can't be
# forgotten by the next endpoint that takes the field.


def clean_name(value: str) -> str:
    name = " ".join(value.split())
    if not name:
        raise unprocessable("institution_name_required")
    if len(name) > MAX_NAME_LEN:
        raise unprocessable("institution_name_too_long", max=MAX_NAME_LEN)
    return name


def clean_slug(value: str) -> str:
    slug = value.strip().lower()
    if len(slug) > MAX_SLUG_LEN or not _SLUG.fullmatch(slug):
        raise unprocessable("institution_slug_invalid")
    return slug


def normalise_domain(value: str) -> str | None:
    """A domain as `accounts.email` holds it after its `@`: lowercased,
    and IDNA-normalised by the same validator, so domains compare like with
    like. `@clinic.lk` is taken to mean `clinic.lk`. None if it isn't one
    an email can have; the placeholder domain (D24), like any `.local` one,
    isn't."""
    domain = value.strip().lower().removeprefix("@")
    if not domain or len(domain) > MAX_DOMAIN_LEN or "@" in domain:
        return None
    try:
        validated = validate_email(f"probe@{domain}", check_deliverability=False)
    except EmailNotValidError:
        return None
    return validated.domain.lower()


def clean_domain(value: str) -> str:
    """`normalise_domain`, or 422 `institution_domain_invalid`."""
    domain = normalise_domain(value)
    if domain is None:
        raise unprocessable("institution_domain_invalid", domain=value.strip())
    return domain


def clean_domains(values: list[str]) -> list[str]:
    return _unique(clean_domain(v) for v in values)


def clean_provider_id(value: str) -> str:
    """A provider ID by the rule the deployment's kratos.yml template
    applies (`^[a-z0-9]+(-[a-z0-9]+)*$`), so an ID the app accepts is one
    the deployment can configure. Not lowercased for you: an ID in capitals
    is refused, not quietly changed into another."""
    provider = value.strip()
    if len(provider) > MAX_PROVIDER_ID_LEN or not _PROVIDER_ID.fullmatch(provider):
        raise unprocessable("institution_provider_invalid", provider=provider)
    return provider


def clean_provider_ids(values: list[str]) -> list[str]:
    return _unique(clean_provider_id(v) for v in values)


def _unique(values) -> list[str]:
    return list(dict.fromkeys(values))


InstitutionName = Annotated[str, AfterValidator(clean_name)]
InstitutionSlug = Annotated[str, AfterValidator(clean_slug)]
EmailDomains = Annotated[list[str], AfterValidator(clean_domains)]
ProviderIds = Annotated[list[str], AfterValidator(clean_provider_ids)]


def slug_base(name: str) -> str:
    """`name` reduced to a slug: accents dropped, lowercase letters and
    digits between hyphens. A name with none of them gives `institution`."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    base = _NOT_SLUG.sub("-", ascii_name.lower()).strip("-")[: MAX_SLUG_LEN - 4].strip("-")
    return base or "institution"


# ── reads ────────────────────────────────────────────────────────────


# FOR KEY SHARE: the institution can't be deleted (or its key changed)
# until the account write commits, but it can still be edited.
_KEY_SHARE = {"read": True, "key_share": True}


def for_account(db: Session, institution_id: uuid.UUID | None) -> Institution | None:
    """The institution an account is being given, or None for none, locked
    until the caller commits (see the module docstring). An ID that names
    none is 422 `institution_not_found`: it's the request's field that's
    wrong, not its URL."""
    if institution_id is None:
        return None
    institution = db.get(Institution, institution_id, with_for_update=_KEY_SHARE)
    if institution is None:
        raise unprocessable("institution_not_found")
    return institution


def institution_for_email(db: Session, email: str) -> Institution | None:
    """The institution whose domains include `email`'s, if any, locked like
    `for_account`'s. Exact matches only: `clinic.lk` doesn't cover
    `mail.clinic.lk`."""
    domain = email.rpartition("@")[2].lower()
    if not domain:
        return None
    return db.scalar(
        select(Institution)
        .where(Institution.email_domains.contains([domain]))
        .with_for_update(**_KEY_SHARE)
    )


def check_may_belong(account: Account) -> None:
    """422 `institution_not_for_sysadmin` for the sys-admin's account (see
    the module docstring)."""
    if account.role == SYSADMIN_ROLE:
        raise unprocessable("institution_not_for_sysadmin")


def ref(db: Session, institution_id: uuid.UUID | None) -> InstitutionRef | None:
    """An account's institution as the account and doctor responses show it."""
    if institution_id is None:
        return None
    institution = db.get(Institution, institution_id)
    return InstitutionRef(id=institution.id, name=institution.name) if institution else None


def refs(db: Session) -> dict[uuid.UUID, InstitutionRef]:
    """Every institution's `ref`, for a list of accounts."""
    return {
        institution_id: InstitutionRef(id=institution_id, name=name)
        for institution_id, name in db.execute(select(Institution.id, Institution.name)).all()
    }


def list_all(db: Session) -> list[Institution]:
    return list(db.scalars(select(Institution).order_by(func.lower(Institution.name))))


def account_counts(db: Session) -> dict[uuid.UUID, int]:
    """How many accounts belong to each institution with any. A rejected
    doctor's tombstone belongs to none (rejecting clears it), so each one
    counted is an account someone can move."""
    return {
        institution_id: count
        for institution_id, count in db.execute(
            select(Account.institution_id, func.count())
            .where(Account.institution_id.is_not(None))
            .group_by(Account.institution_id)
        ).all()
    }


# ── writes ───────────────────────────────────────────────────────────


def create(
    db: Session,
    *,
    name: str,
    email_domains: list[str],
    kratos_provider_ids: list[str],
    sso_required: bool,
    slug: str | None = None,
    actor: str,
) -> Institution:
    """Add an institution, checking the rules above, and commit. `slug` is
    derived from the name when not given."""
    _lock(db)
    _check_sso(sso_required, kratos_provider_ids)
    _check_name_free(db, name)
    _check_domains_free(db, email_domains)
    _check_providers_free(db, kratos_provider_ids)
    institution = Institution(
        id=uuid.uuid4(),
        name=name,
        slug=_slug_free(db, slug) if slug is not None else _derive_slug(db, name),
        email_domains=email_domains,
        kratos_provider_ids=kratos_provider_ids,
        sso_required=sso_required,
    )
    db.add(institution)
    auth_events.record(
        db, auth_events.INSTITUTION_CREATED, actor=actor, detail=_snapshot(institution),
    )
    db.commit()
    db.refresh(institution)
    return institution


# The fields `update` takes, by their column names.
UPDATABLE = ("name", "slug", "email_domains", "kratos_provider_ids", "sso_required")


def update(
    db: Session, institution_id: uuid.UUID, changes: dict[str, Any], *, actor: str,
) -> Institution:
    """Apply `changes` (column name → new value; a `slug` of None derives
    it from the name again), checking the rules above, and commit. 404
    `institution_not_found` if there's no such institution, or no longer."""
    unknown = set(changes) - set(UPDATABLE)
    if unknown:
        raise ValueError(f"not updatable: {sorted(unknown)}")
    institution = _get_locked(db, institution_id)
    before = _snapshot(institution)
    name = changes.get("name", institution.name)
    domains = changes.get("email_domains", institution.email_domains)
    providers = changes.get("kratos_provider_ids", institution.kratos_provider_ids)
    sso_required = changes.get("sso_required", institution.sso_required)

    _check_sso(sso_required, providers)
    if "name" in changes:
        _check_name_free(db, name, other_than=institution.id)
    if "email_domains" in changes:
        _check_domains_free(db, domains, other_than=institution.id)
    if "kratos_provider_ids" in changes:
        _check_providers_free(db, providers, other_than=institution.id)
    if "slug" in changes:
        slug = changes["slug"]
        institution.slug = (
            _slug_free(db, slug, other_than=institution.id)
            if slug is not None
            else _derive_slug(db, name, other_than=institution.id)
        )
    institution.name = name
    institution.email_domains = list(domains)
    institution.kratos_provider_ids = list(providers)
    institution.sso_required = sso_required

    after = _snapshot(institution)
    changed = {k: {"from": before[k], "to": after[k]} for k in after if before[k] != after[k]}
    if changed:
        # The database's clock, as created_at's.
        institution.updated_at = func.now()
        auth_events.record(
            db, auth_events.INSTITUTION_UPDATED, actor=actor,
            detail={"institution_id": str(institution.id), "name": institution.name, "changes": changed},
        )
    if sso_required and not before["sso_required"]:
        # Sessions minted by a password sign-in would otherwise outlast
        # the requirement: everyone signs in again, through the
        # institution. Never the sys-admin, who can't belong to one.
        for account in db.scalars(select(Account).where(
            Account.institution_id == institution.id, Account.role != SYSADMIN_ROLE,
        )):
            revoke_sessions(account, reason=SSO_REQUIRED, actor=actor)
    db.commit()
    db.refresh(institution)
    return institution


def delete(db: Session, institution_id: uuid.UUID, *, actor: str) -> None:
    """Delete an institution no account belongs to, and commit; 409
    `institution_in_use` with the number of accounts otherwise, and 404
    `institution_not_found` if there's no such institution, or no longer."""
    institution = _get_locked(db, institution_id)
    in_use = _count_accounts(db, institution_id)
    if in_use:
        raise conflict("institution_in_use", accounts=in_use)
    auth_events.record(
        db, auth_events.INSTITUTION_DELETED, actor=actor, detail=_snapshot(institution),
    )
    db.delete(institution)
    try:
        db.commit()
    except IntegrityError as exc:
        # An account given this institution since the count: its write
        # locked the institution (`for_account`), so the delete waited for
        # it to commit, and the foreign key refused.
        db.rollback()
        if _constraint(exc) == "accounts_institution_id_fkey":
            raise conflict("institution_in_use", accounts=_count_accounts(db, institution_id)) from exc
        raise


def set_account_institution(
    db: Session, idp: IdentityProvider, account: Account, institution: Institution | None,
    *, actor: str,
) -> None:
    """Move an account to `institution` (or none), recording the change.
    The caller commits. The sys-admin can't be given one.

    A change resets the account's institution sign-in (#262): its links
    were to the old institution's provider and mean nothing at the new
    one, and an accepted link kept would stop the new one being accepted.
    Kratos's links are removed first: if Kratos doesn't answer
    (`IdentityError`), nothing in the app has changed yet and the caller's
    change fails whole. Moving into an institution that requires its own
    sign-in, from one that doesn't (or none), ends the account's sessions,
    as turning the requirement on does (`update`)."""
    if institution is not None:
        check_may_belong(account)
    new_id = institution.id if institution is not None else None
    if account.institution_id == new_id:
        return
    old = db.get(Institution, account.institution_id) if account.institution_id else None
    _reset_links(db, idp, account, actor=actor, reason=auth_events.ACCOUNT_INSTITUTION_CHANGED)
    account.institution_id = new_id
    auth_events.record(
        db, auth_events.ACCOUNT_INSTITUTION_CHANGED, account=account, actor=actor,
        detail={"from": _ref(old), "to": _ref(institution)},
    )
    if (
        institution is not None
        and institution.sso_required
        and not (old is not None and old.sso_required)
    ):
        revoke_sessions(account, reason=SSO_REQUIRED, actor=actor)


# ── Kratos's providers ───────────────────────────────────────────────

# How long a reading of Kratos's providers is used. A provider added to
# kratos.yml shows within this, plus Kratos's own reload (§9.1).
PROVIDER_STATUS_TTL_SECONDS = 30.0
# A Kratos that didn't answer is asked again sooner.
PROVIDER_STATUS_RETRY_SECONDS = 5.0

_status_lock = Lock()
# (when read, the providers or None if Kratos didn't answer)
_status: tuple[float, frozenset[str] | None] | None = None


def configured_providers(idp: IdentityProvider) -> frozenset[str] | None:
    """The provider IDs Kratos offers at sign-in, or None if it didn't
    answer. Never raises: the institutions list works without Kratos.

    Cached briefly, since each reading creates a login flow. One request
    asks at a time; while it does, the others answer with the last reading.
    """
    global _status
    cached = _status
    if _fresh(cached):
        return cached[1]  # type: ignore[index]
    if not _status_lock.acquire(blocking=cached is None):
        assert cached is not None
        return cached[1]
    try:
        cached = _status
        if _fresh(cached):
            return cached[1]  # type: ignore[index]
        try:
            configured: frozenset[str] | None = idp.configured_oidc_providers()
        except Exception:
            _logger.warning("couldn't read Kratos's OIDC providers", exc_info=True)
            configured = None
        _status = (time.monotonic(), configured)
        return configured
    finally:
        _status_lock.release()


def _fresh(cached: tuple[float, frozenset[str] | None] | None) -> bool:
    if cached is None:
        return False
    ttl = PROVIDER_STATUS_TTL_SECONDS if cached[1] is not None else PROVIDER_STATUS_RETRY_SECONDS
    return time.monotonic() - cached[0] < ttl


def provider_status(configured: frozenset[str] | None, provider_id: str) -> ProviderStatus:
    if configured is None:
        return "unknown"
    return "configured" if provider_id in configured else "not_configured"


def clear_provider_cache() -> None:
    """For tests."""
    global _status
    _status = None


# ── signing in with an institution (plan §9.3, §9.4, #262) ───────────


@dataclass(frozen=True)
class SignInChoice:
    """An institution someone can sign in with, and the Kratos provider
    the login page submits for it."""
    name: str
    slug: str
    provider_id: str


def _choice(institution: Institution, configured: frozenset[str]) -> SignInChoice | None:
    """The institution with the first of its providers Kratos offers, if any."""
    provider = next((p for p in institution.kratos_provider_ids if p in configured), None)
    if provider is None:
        return None
    return SignInChoice(name=institution.name, slug=institution.slug, provider_id=provider)


def sign_in_choices(db: Session, idp: IdentityProvider) -> list[SignInChoice]:
    """Every institution with a provider Kratos offers, by name. None while
    Kratos doesn't answer: nobody could sign in with one then anyway."""
    configured = configured_providers(idp)
    if not configured:
        return []
    choices = (_choice(institution, configured) for institution in list_all(db))
    return [choice for choice in choices if choice is not None]


def discover(db: Session, idp: IdentityProvider, domain: str) -> SignInChoice | None:
    """The institution whose email domains include `domain`, if Kratos
    offers one of its providers. Exact domains only, as for a new account.

    The login page sends only the part of the email after its `@`, so
    nobody's address is in a URL or a log, and whether anyone has an
    account at the domain is never looked up. 422 `domain_invalid` if it
    isn't a domain an email can have."""
    normalised = normalise_domain(domain)
    if normalised is None:
        raise unprocessable("domain_invalid")
    configured = configured_providers(idp)
    if not configured:
        return None
    institution = db.scalar(
        select(Institution).where(Institution.email_domains.contains([normalised]))
    )
    return _choice(institution, configured) if institution is not None else None


# The callback's refusals (plan §9.3).
SSO_REQUIRED = "sso_required"  # not signed in through the institution
# Not signed in through the institution, by an account whose identity holds
# no institution link now (never linked, reset, moved, or unlinked in Account
# security): it links from Account security first (#263).
SSO_LINK_NEEDED = "sso_link_needed"
SSO_LINK_UNRECOGNISED = "sso_link_unrecognised"  # a link the app hasn't accepted


@dataclass(frozen=True)
class SsoRefusal:
    """Why the callback refuses a sign-in, and the institution's slug."""
    code: str
    institution: str


def _link_provider(link: str) -> str | None:
    """The provider of a `<provider>:<subject>` link; None if it isn't one."""
    provider, colon, subject = link.partition(":")
    return provider if colon and provider and subject else None


# How a person's institution sign-in stands (#273), from the links their
# identity holds now and the ones the app accepted (`link_state`).
LINKED: Final = "linked"
NOT_LINKED: Final = "not_linked"
NEEDS_RESET: Final = "needs_reset"
# Kratos didn't answer, so the links held now aren't known.
UNKNOWN: Final = "unknown"
# No identity yet: they haven't used a setup code, so there's nothing to
# link from until they do.
NOT_SET_UP: Final = "not_set_up"
LinkState = Literal["linked", "not_linked", "needs_reset"]
SignInState = Literal["linked", "not_linked", "needs_reset", "unknown", "not_set_up"]


def link_state(held: list[str], accepted: list[str], own: Iterable[str]) -> LinkState:
    """How the links an identity holds now (`held`) stand for an account
    that has accepted `accepted`, at an institution whose providers are
    `own` (plan §9.3). The callback refuses by it (`check_sign_in`), and
    the account panels and readiness show it, so they can't disagree:
    - none: `not_linked`. Under "SSO required" they're sent to link
      (`sso_link_needed`); they can do it themselves.
    - exactly one, to one of the institution's providers, that is the
      accepted one, or nothing is accepted yet (first use accepts it):
      `linked`. Signing in with the institution goes through.
    - anything else (another provider's, two or more, one that isn't the
      accepted one): `needs_reset`. Under "SSO required" it's
      `sso_link_unrecognised` until an admin resets it."""
    if not held:
        return NOT_LINKED
    if (
        len(held) == 1
        and _link_provider(held[0]) in set(own)
        and (not accepted or held[0] in accepted)
    ):
        return LINKED
    return NEEDS_RESET


def check_sign_in(
    db: Session, idp: IdentityProvider, account: Account, identity_id: uuid.UUID, amr: Any,
) -> SsoRefusal | None:
    """Plan §9.3 at the callback, once the gate has passed: None to let the
    sign-in through, or why it is refused.

    Neither Hydra nor the ID token names the provider, and Kratos links any
    provider it offers for whoever holds a privileged session, a password
    sign-in's included. So the app keeps the links it has accepted as the
    account's own (`accounts.sso_links`):
    - **Accepting one.** An SSO sign-in (`amr` has `oidc`) by an account
      that belongs to an institution and has accepted no link yet, whose
      identity holds exactly one link and that link is to one of the
      institution's providers, accepts that link. Whether or not the
      institution requires its sign-in, so staff who link before it does
      are already known. Trust on first use: someone with the password who
      links their own institution account before the owner ever signs in
      with theirs is accepted instead, until an admin resets it.
    - **Requiring it.** For an account whose institution has
      `sso_required` (never the sys-admin), a sign-in without `oidc` is
      always refused (which way, below). One with `oidc` goes by
      `link_state` once a first link is accepted: `linked` (the one link
      held is the accepted one, and the institution's, so it signed in
      through the institution) goes through; `not_linked` is
      `sso_required`; `needs_reset` (a link that isn't accepted, or isn't
      to one of the institution's providers, or a second) is
      `sso_link_unrecognised`.
    - **Which refusal, without `oidc`** (#263). The links the identity
      holds now decide (`link_state`), whatever was accepted before (the
      person may have unlinked in Account security since):
      - `not_linked`: `sso_link_needed`, to link in Kratos's settings flow
        first; but `sso_required` if Kratos offers none of the
        institution's providers, so there's nothing to link with and only
        an admin can help;
      - `linked` (accepted, or able to be on first use): `sso_required`,
        as signing in with it goes through;
      - `needs_reset` (another IdP account linked after an unlink, another
        provider's, two): `sso_link_unrecognised`, for an admin.

    The caller commits an accepted link with the sign-in. Raises
    `IdentityError` if Kratos doesn't answer while the institution requires
    its sign-in; otherwise the sign-in goes ahead, and a link is accepted
    at a later one.
    """
    if account.role == SYSADMIN_ROLE or account.institution_id is None:
        return None
    institution = db.get(Institution, account.institution_id)
    if institution is None:
        return None
    required = institution.sso_required
    own = set(institution.kratos_provider_ids)
    if not (isinstance(amr, list) and "oidc" in amr):
        if not required:
            return None
        return _refusal_without_oidc(idp, account, identity_id, institution.slug, own)
    if not required and account.sso_links:
        return None

    try:
        links = idp.oidc_links(identity_id)
    except IdentityError:
        if required:
            raise
        _logger.warning("couldn't read %s's institution links to accept one", account.username)
        return None
    # First use: with nothing accepted, a link that counts as `linked` is
    # one the account can accept.
    if not account.sso_links and link_state(links, [], own) == LINKED:
        account.sso_links = [links[0]]
        auth_events.record(
            db, auth_events.SSO_LINK_ACCEPTED, account=account,
            detail={"institution_id": str(institution.id), "provider": _link_provider(links[0])},
        )
    if not required:
        return None
    state = link_state(links, account.sso_links, own)
    if state == LINKED:
        return None
    if state == NOT_LINKED:
        return SsoRefusal(SSO_REQUIRED, institution.slug)
    return SsoRefusal(SSO_LINK_UNRECOGNISED, institution.slug)


def _refusal_without_oidc(
    idp: IdentityProvider, account: Account, identity_id: uuid.UUID, slug: str, own: set[str],
) -> SsoRefusal:
    """`check_sign_in`'s refusal of a sign-in without `oidc` where the
    institution requires its own: by the links the identity holds now."""
    held = idp.oidc_links(identity_id)  # IdentityError: the caller fails closed
    state = link_state(held, account.sso_links, own)
    if state == NOT_LINKED:
        # Kratos not saying (None): send them to link; Account security
        # says so if there's nothing to link with after all.
        configured = configured_providers(idp)
        if configured is not None and not own & configured:
            return SsoRefusal(SSO_REQUIRED, slug)
        return SsoRefusal(SSO_LINK_NEEDED, slug)
    if state == LINKED:
        return SsoRefusal(SSO_REQUIRED, slug)
    return SsoRefusal(SSO_LINK_UNRECOGNISED, slug)


def reset_sign_in(
    db: Session, idp: IdentityProvider, account: Account, *, actor: str,
) -> list[str]:
    """An admin's "Reset institution sign-in": forget the account's
    accepted links, remove every institution link its identity holds, so
    the next one it links is accepted afresh, and end its sessions: one
    may have come through a link that wasn't theirs. Returns the providers
    whose links were removed. Recorded in `auth_events`, and committed.

    The app's sessions end first, with a commit, as a password reset's do
    (`setup_codes.reset_credentials`), so Kratos failing part way
    (`IdentityError`) leaves the person signed out of the app. The links,
    Kratos's sessions and the accepted links follow; retrying is safe."""
    revoke_sessions(account, reason=auth_events.SSO_LINKS_RESET, actor=actor)
    db.commit()
    removed = _reset_links(db, idp, account, actor=actor, always=True)
    if account.kratos_identity_id is not None:
        idp.revoke_sessions(account.kratos_identity_id)  # Kratos's, and Hydra's
    db.commit()
    return removed


def _reset_links(
    db: Session, idp: IdentityProvider, account: Account, *, actor: str,
    reason: str | None = None, always: bool = False,
) -> list[str]:
    """Remove the identity's institution links in Kratos, then forget the
    account's accepted ones, recording `sso_links_reset` (always, or when
    there was something to reset). Kratos first: if it doesn't answer,
    `IdentityError` before the app changes anything. Returns the providers
    whose links were removed. The caller commits."""
    removed: list[str] = []
    if account.kratos_identity_id is not None:
        for link in idp.oidc_links(account.kratos_identity_id):
            idp.remove_oidc_link(account.kratos_identity_id, link)
            removed.append(link.partition(":")[0])
    providers = sorted(set(removed))
    forgotten = len(account.sso_links)
    account.sso_links = []
    if always or removed or forgotten:
        auth_events.record(
            db, auth_events.SSO_LINKS_RESET, account=account, actor=actor, reason=reason,
            detail={"removed": providers, "accepted_forgotten": forgotten},
        )
    return providers


# ── who has linked (#273) ────────────────────────────────────────────

# The most accounts `readiness` looks up in one request, and how many it
# asks Kratos about at a time (`oidc_links_by_identity`): ten calls at
# most, and one that fails leaves only its own hundred unknown.
READINESS_MAX_PEOPLE = 1000
READINESS_BATCH_SIZE = 100


def sign_in_state(db: Session, idp: IdentityProvider, account: Account) -> SignInState | None:
    """The account's institution sign-in for whoever manages it: its
    `link_state`, `not_set_up` if it has no identity yet, `unknown` if
    Kratos doesn't answer, or None if it belongs to no institution. One
    Kratos call at most."""
    institution = db.get(Institution, account.institution_id) if account.institution_id else None
    if institution is None:
        return None
    if account.kratos_identity_id is None:
        return NOT_SET_UP
    try:
        held = idp.oidc_links(account.kratos_identity_id)
    except IdentityError:
        _logger.warning("couldn't read %s's institution links", account.username)
        return UNKNOWN
    return link_state(held, account.sso_links, institution.kratos_provider_ids)


@dataclass(frozen=True)
class Readiness:
    """How many of an institution's accounts have linked their institution
    account (`link_state`), before "SSO required" is turned on. `people`
    are the ones who can sign in; `not_counted` the others: disabled, a
    doctor deactivated or rejected, or not set up yet (no identity, so
    nothing to link from). `checked` is how many people were looked up:
    all of them, or the first `READINESS_MAX_PEOPLE` by username.
    `unknown` counts those Kratos didn't answer for."""
    people: int
    checked: int
    linked: int
    not_linked: int
    needs_reset: int
    unknown: int
    not_counted: int

    @property
    def partial(self) -> bool:
        return self.unknown > 0 or self.checked < self.people


def readiness(db: Session, idp: IdentityProvider, institution_id: uuid.UUID) -> Readiness:
    """Count the institution's accounts by `link_state`. Those who can
    sign in are looked up in Kratos `READINESS_BATCH_SIZE` at a time, up
    to `READINESS_MAX_PEOPLE`; those a lookup fails for are `unknown`,
    the rest keep their state. 404 `institution_not_found`."""
    institution = db.get(Institution, institution_id)
    if institution is None:
        raise not_found("institution_not_found")
    rows = db.execute(
        select(
            Account.kratos_identity_id, Account.sso_links, Account.disabled_at,
            Doctor.active.label("doctor_active"),
        )
        .outerjoin(Doctor, Doctor.username == Account.username)
        .where(Account.institution_id == institution_id)
        .order_by(Account.username)
    ).all()
    # Not those `post_login_gate` refuses (a doctor awaiting approval is
    # counted: they'll sign in once approved), nor those with no identity.
    people = [
        r for r in rows
        if r.kratos_identity_id is not None and r.disabled_at is None
        and r.doctor_active is not False
    ]
    checked = people[:READINESS_MAX_PEOPLE]
    own = institution.kratos_provider_ids
    counts: Counter[str] = Counter()
    for start in range(0, len(checked), READINESS_BATCH_SIZE):
        batch = checked[start:start + READINESS_BATCH_SIZE]
        try:
            held = idp.oidc_links_by_identity([r.kratos_identity_id for r in batch])
        except IdentityError:
            _logger.warning(
                "couldn't read %d of %s's institution links", len(batch), institution.slug,
            )
            counts[UNKNOWN] += len(batch)
            continue
        counts.update(
            link_state(held.get(r.kratos_identity_id, []), r.sso_links, own) for r in batch
        )
    return Readiness(
        people=len(people), checked=len(checked),
        linked=counts[LINKED], not_linked=counts[NOT_LINKED],
        needs_reset=counts[NEEDS_RESET], unknown=counts[UNKNOWN],
        not_counted=len(rows) - len(people),
    )


# ── helpers ──────────────────────────────────────────────────────────


def _lock(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": INSTITUTIONS_LOCK_KEY})


def _count_accounts(db: Session, institution_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.count()).select_from(Account).where(Account.institution_id == institution_id)
    ) or 0


def _get_locked(db: Session, institution_id: uuid.UUID) -> Institution:
    """The institution, read under the lock: what another write committed
    while this one waited, a deletion included, is seen."""
    _lock(db)
    institution = db.get(Institution, institution_id, populate_existing=True)
    if institution is None:
        raise not_found("institution_not_found")
    return institution


def _check_sso(sso_required: bool, providers: list[str]) -> None:
    if sso_required and not providers:
        raise unprocessable("institution_sso_needs_provider")


def _others(query, other_than: uuid.UUID | None):
    return query.where(Institution.id != other_than) if other_than is not None else query


def _check_name_free(db: Session, name: str, *, other_than: uuid.UUID | None = None) -> None:
    taken = db.scalar(_others(
        select(Institution.id).where(func.lower(Institution.name) == func.lower(name)),
        other_than,
    ).limit(1))
    if taken is not None:
        raise unprocessable("institution_name_taken")


def _check_domains_free(
    db: Session, domains: list[str], *, other_than: uuid.UUID | None = None,
) -> None:
    if not domains:
        return
    row = db.execute(_others(
        select(Institution.name, Institution.email_domains)
        .where(Institution.email_domains.overlap(domains)),
        other_than,
    ).limit(1)).first()
    if row is not None:
        domain = next(d for d in domains if d in row.email_domains)
        raise unprocessable("institution_domain_taken", domain=domain, institution=row.name)


def _check_providers_free(
    db: Session, providers: list[str], *, other_than: uuid.UUID | None = None,
) -> None:
    if not providers:
        return
    row = db.execute(_others(
        select(Institution.name, Institution.kratos_provider_ids)
        .where(Institution.kratos_provider_ids.overlap(providers)),
        other_than,
    ).limit(1)).first()
    if row is not None:
        provider = next(p for p in providers if p in row.kratos_provider_ids)
        raise unprocessable("institution_provider_taken", provider=provider, institution=row.name)


def _slugs_like(db: Session, base: str, other_than: uuid.UUID | None) -> set[str]:
    return set(db.scalars(_others(
        select(Institution.slug).where(
            (Institution.slug == base) | Institution.slug.like(f"{base}-%")
        ),
        other_than,
    )))


def _slug_free(db: Session, slug: str, *, other_than: uuid.UUID | None = None) -> str:
    if slug in _slugs_like(db, slug, other_than):
        raise unprocessable("institution_slug_taken")
    return slug


def _derive_slug(db: Session, name: str, *, other_than: uuid.UUID | None = None) -> str:
    """The name's slug, or the slug with `-2`, `-3`… if it's taken."""
    base = slug_base(name)
    taken = _slugs_like(db, base, other_than)
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def _snapshot(institution: Institution) -> dict[str, Any]:
    return {
        "institution_id": str(institution.id),
        "name": institution.name,
        "slug": institution.slug,
        "email_domains": list(institution.email_domains or []),
        "kratos_provider_ids": list(institution.kratos_provider_ids or []),
        "sso_required": bool(institution.sso_required),
    }


def _ref(institution: Institution | None) -> dict[str, str] | None:
    if institution is None:
        return None
    return {"id": str(institution.id), "name": institution.name}


def _constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)
