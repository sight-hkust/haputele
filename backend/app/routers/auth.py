"""Signing in and out (plan §2.2–§2.5, §5.2(i)).

Sign-in goes through Hydra, with Kratos as its login provider:

    GET /auth/login?next=      → Hydra /oauth2/auth (state, nonce, PKCE)
    Hydra → /login?login_challenge=…, the Kratos form (frontend)
    Hydra → GET /auth/consent  → accepted for our own client
    Hydra → GET /auth/callback → the app's session cookie, then `next`

Sign-out is `POST /auth/logout`, which clears the app's cookies and hands the
browser Hydra's logout URL; Hydra then calls GET /auth/logout/challenge and
ends the Kratos session.

The four GET endpoints are browser navigations, not API calls, so they answer
with redirects and stay out of the OpenAPI schema. Whatever goes wrong, they
send the browser to `/login?error=<code>` (copy in the frontend's
error-codes.ts), never to a JSON error page.

There's no local login: the app never sees a password (D28).
"""
import hmac
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, TypeVar
from urllib.parse import urlencode

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import CurrentUser, current_user, db_dep, require_csrf
from ..errors import forbidden
from ..models import Account, Doctor
from ..schemas import LogoutOut, MeOut
from ..security import (
    OIDC_IDT_COOKIE_NAME,
    OIDC_TX_TOKEN_TYPE,
    SESSION_COOKIE_NAME,
    SESSION_TOKEN_TYPE,
    clear_oidc_tx_cookie,
    clear_session_cookies,
    create_oidc_tx_token,
    create_token,
    decode_token,
    generate_csrf_token,
    oidc_tx_cookie_name,
    set_oidc_idt_cookie,
    set_oidc_tx_cookie,
    set_session_cookies,
)
from ..services import auth_events, first_run, institutions, oidc
from ..services.identity import SESSION_COOKIE, IdentityError, IdentityProvider, get_identity_provider
from ..services.oidc import (
    ChallengeAlreadyHandled,
    HydraAdmin,
    HydraUnavailable,
    OidcClient,
    OidcError,
    get_hydra_admin,
    get_oidc_client,
)


router = APIRouter(prefix="/auth", tags=["auth"])
_logger = logging.getLogger("haputele.auth")

# Codes the sign-in endpoints put in /login?error=…, besides the gate's own
# (account_disabled, account_rejected, account_pending_approval).
SIGN_IN_EXPIRED = "sign_in_expired"  # no matching sign-in in progress
SIGN_IN_FAILED = "sign_in_failed"  # Hydra refused, or the ID token didn't check out
IDENTITY_UNAVAILABLE = "identity_unavailable"  # Hydra or Kratos didn't answer
ACCOUNT_NOT_FOUND = "account_not_found"  # a Kratos identity with no account
# The account's institution requires signing in through its own provider
# (plan §9.3), and this sign-in didn't. `institution=<slug>` names it.
SSO_REQUIRED = institutions.SSO_REQUIRED
# The same, for an account with no accepted link: it links first, from
# Account security, with the Kratos session this sign-in leaves (#263).
SSO_LINK_NEEDED = institutions.SSO_LINK_NEEDED
# It did, but its identity holds an institution link the app hasn't
# accepted as the account's own (§9.3): an admin resets it.
SSO_LINK_UNRECOGNISED = institutions.SSO_LINK_UNRECOGNISED

# A session shorter than this isn't worth minting: the Kratos sign-in it
# would come from is about to end (see the callback). A login Hydra
# remembers can't carry an auth_time older than the lifespan: Kratos
# v26.2.0 accepts Hydra logins with RememberFor = its session lifespan
# (upstream hydra/hydra.go:94), so the remembered login ends with it.
_MIN_SESSION_SECONDS = 60


def post_login_gate(db: Session, account: Account) -> None:
    """Refuse a session to an account that may not sign in, with a code
    that tells its owner why. Call only once the credentials are verified.

    Later changes don't need this check: disabling an account or rejecting
    or deactivating a doctor also bumps `session_version`, which ends any
    session already issued.
    """
    if account.disabled_at is not None:
        raise forbidden("account_disabled")
    if account.role != "doctor":
        return
    doctor = db.scalar(select(Doctor).where(Doctor.username == account.username))
    if doctor is None:
        return
    # Rejection first: a rejected doctor is also inactive, and should see
    # why rather than a generic "disabled". Inactive before pending: a
    # doctor deactivated while still awaiting approval is not waiting on an
    # approval email any more.
    if doctor.rejected_at is not None:
        raise forbidden("account_rejected")
    if not doctor.active:
        raise forbidden("account_disabled")
    if doctor.approved_at is None:
        raise forbidden("account_pending_approval")


# ── Signing in through Hydra ────────────────────────────────────────────


_R = TypeVar("_R", bound=Response)


def _no_store(response: _R) -> _R:
    response.headers["Cache-Control"] = "no-store"
    return response


def _login_error(
    code: str, next_path: str = "/", *, sign_out: bool = False, institution: Optional[str] = None,
) -> RedirectResponse:
    """Back to the login page with `code`, and the slug of the
    `institution` to sign in with, if it's that kind of refusal.

    `sign_out` also clears the app's cookies. Pass it only when this
    browser really was signing in (a valid `oidc_tx` for the state): the
    sign-in that just failed may have been someone else's, so the browser
    shouldn't stay signed in as either. These are plain GETs any site can
    link to, so without that proof they leave the cookies alone; otherwise
    a link would sign anyone out.
    """
    query = {"error": code}
    if institution is not None:
        query["institution"] = institution
    if next_path != "/":
        query["next"] = next_path
    response = RedirectResponse(oidc.app_url("/login?" + urlencode(query)), status_code=303)
    if sign_out:
        clear_session_cookies(response)
    _no_store(response)
    return response


@router.get("/login", include_in_schema=False)
def start_login(next_: Optional[str] = Query(None, alias="next")) -> RedirectResponse:
    """Start a sign-in: remember it in an `oidc_tx` cookie and send the
    browser to Hydra. Needs nothing from Hydra itself, so it works (and
    Hydra's own page says so) even while Hydra is down."""
    auth = oidc.start()
    tx = create_oidc_tx_token(
        state=auth.state, nonce=auth.nonce, verifier=auth.verifier,
        next_path=oidc.safe_next(next_),
    )
    response = RedirectResponse(auth.url, status_code=302)
    set_oidc_tx_cookie(response, auth.state, tx)
    _no_store(response)
    return response


def _sign_in_in_progress(request: Request, state: Optional[str]) -> Optional[dict[str, Any]]:
    """The `oidc_tx` cookie for `state`, if it's ours, unexpired and for
    exactly this state."""
    if not state:
        return None
    raw = request.cookies.get(oidc_tx_cookie_name(state))
    if not raw:
        return None
    try:
        tx = decode_token(raw, typ=OIDC_TX_TOKEN_TYPE)
    except jwt.PyJWTError:
        return None
    if not hmac.compare_digest(str(tx.get("sub", "")).encode(), state.encode()):
        return None
    if not all(isinstance(tx.get(key), str) for key in ("nonce", "verifier", "next")):
        return None
    return tx


def _account_for(db: Session, subject: Any) -> Optional[Account]:
    """The account whose Kratos identity is `subject` (the ID token's `sub`)."""
    try:
        identity_id = uuid.UUID(str(subject))
    except ValueError:
        return None
    return db.scalar(select(Account).where(Account.kratos_identity_id == identity_id))


def _record_refusal(
    db: Session, code: str, subject: str, account: Optional[Account],
) -> None:
    """Record a refused sign-in in the audit trail (§8.7), with the code
    the person was shown as its reason."""
    try:
        identity_id = uuid.UUID(str(subject))
    except ValueError:
        identity_id = None
    _record_if_possible(
        db, auth_events.SIGN_IN_REFUSED, account=account, identity_id=identity_id, reason=code,
    )


def _record_if_possible(db: Session, event: str, **kwargs: Any) -> None:
    """Record and commit an auth event, logging a failure: the refusal or
    the sign-out it records goes ahead regardless, since neither must
    depend on the audit trail being writable."""
    try:
        auth_events.record(db, event, **kwargs)
        db.commit()
    except Exception:
        db.rollback()
        _logger.exception("couldn't record %s in the audit trail", event)


def _end_this_sign_in(idp: IdentityProvider, request: Request, sid: Any) -> None:
    """End only the sessions behind this sign-in: Hydra's login session
    the ID token's `sid` names, and the Kratos session this browser holds,
    as `POST /auth/kratos/sign-out` ends it. Not the identity's others:
    anyone with the password can cause an institution's refusal, and
    mustn't sign its owner out everywhere by it. Best effort."""
    if isinstance(sid, str) and sid:
        try:
            idp.end_login_session(sid)
        except IdentityError as exc:
            _logger.warning("couldn't end Hydra login session %s: %s", sid, exc)
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        try:
            idp.end_browser_session(cookie)
        except IdentityError as exc:
            _logger.warning("couldn't end this browser's Kratos session: %s", exc)


def _end_identity_sessions(idp: IdentityProvider, subject: str) -> None:
    """End the Kratos (and Hydra) sessions behind a refused sign-in, so the
    next attempt asks for a password instead of signing the same person
    straight back in. Best effort: the app has already refused them."""
    try:
        idp.revoke_sessions(uuid.UUID(subject))
    except (ValueError, IdentityError) as exc:
        _logger.warning("couldn't end the sessions of identity %s: %s", subject, exc)


@router.get("/callback", include_in_schema=False)
def callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
    db: Session = Depends(db_dep),
    client: OidcClient = Depends(get_oidc_client),
    idp: IdentityProvider = Depends(get_identity_provider),
) -> RedirectResponse:
    """Hydra's answer (§2.2 steps 6–7): check `state`, exchange the code,
    verify the ID token, find the account, and run the gate and its
    institution's sign-in rules (§9.3: accept its first link, and hold it
    to "SSO required"). Then mint the session for the ID token's subject,
    whoever was signed in before."""
    tx = _sign_in_in_progress(request, state)
    next_path = tx["next"] if tx else "/"

    def fail(
        code_: str, subject: Optional[str] = None, account: Optional[Account] = None,
        *, institution: Optional[str] = None, only_this_sign_in: bool = False, sid: Any = None,
    ) -> RedirectResponse:
        if subject is not None:
            # Recorded only for a verified ID token, whose identity is
            # known: the callback is a plain GET any site can trigger, and
            # the rest only reach the log.
            _record_refusal(db, code_, subject, account)
            if code_ == SSO_LINK_NEEDED:
                # Ends nothing: Account security links with this browser's
                # Kratos session, and ending Hydra's login session would end
                # it too (Hydra revokes the Kratos session it was accepted
                # with, `urls.identity_provider`) [verified-live on v26.2.0].
                # Hydra remembering this sign-in signs nobody in: its AMR is
                # still the password's, refused here each time.
                pass
            elif only_this_sign_in:
                _end_this_sign_in(idp, request, sid)
            else:
                _end_identity_sessions(idp, subject)
        # Signed out only if this browser started the sign-in; a verified
        # ID token (`subject`) implies that, since the exchange needs `tx`.
        response = _login_error(code_, next_path, sign_out=tx is not None, institution=institution)
        if state:
            clear_oidc_tx_cookie(response, state)
        return response

    if error:
        _logger.info("sign-in ended by Hydra: %s (%s)", error, error_description)
        return fail(SIGN_IN_FAILED)
    if tx is None or not code:
        # No sign-in in progress for this state: it took over 10 minutes,
        # was started in another browser, or this callback was replayed.
        return fail(SIGN_IN_EXPIRED)

    try:
        id_token = client.exchange_code(code, tx["verifier"])
        claims = client.verify_id_token(id_token, tx["nonce"])
    except HydraUnavailable as exc:
        _logger.warning("sign-in: Hydra unavailable: %s", exc)
        return fail(IDENTITY_UNAVAILABLE)
    except OidcError as exc:
        _logger.warning("sign-in refused: %s", exc)
        return fail(SIGN_IN_FAILED)

    subject = claims["sub"]
    account = _account_for(db, subject)
    if account is None:
        _logger.warning("sign-in by identity %s, which has no account", subject)
        return fail(ACCOUNT_NOT_FOUND, subject)
    try:
        post_login_gate(db, account)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return fail(str(detail.get("error", "forbidden")), subject, account)
    # Plan §9.3: the first institution link an account signs in with is
    # accepted as its own, and an institution that requires SSO lets its
    # accounts in only through accepted links to its own providers. The
    # sys-admin is never held to it. Its refusals end only this sign-in,
    # and `sso_link_needed` leaves this browser's Kratos session to link with.
    try:
        refusal = institutions.check_sign_in(
            db, idp, account, uuid.UUID(str(subject)), claims.get("amr"),
        )
    except IdentityError as exc:
        _logger.warning("sign-in by %s: couldn't read its links: %s", account.username, exc)
        return fail(
            IDENTITY_UNAVAILABLE, subject, account, only_this_sign_in=True, sid=claims.get("sid"),
        )
    if refusal is not None:
        _logger.info(
            "sign-in by %s refused: %s (%s, amr %s)",
            account.username, refusal.code, refusal.institution, claims.get("amr"),
        )
        return fail(
            refusal.code, subject, account, only_this_sign_in=True, sid=claims.get("sid"),
            # Named so the login page can offer it; an unrecognised link
            # is for an admin to reset.
            institution=(
                refusal.institution if refusal.code in (SSO_REQUIRED, SSO_LINK_NEEDED) else None
            ),
        )

    # D9: the session never outlives the Kratos sign-in it came from.
    now = datetime.now(timezone.utc)
    kratos_session_ends = datetime.fromtimestamp(claims["auth_time"], tz=timezone.utc) + timedelta(
        minutes=settings.KRATOS_SESSION_LIFESPAN_MIN
    )
    minted_version = account.session_version
    token, expires = create_token(
        account.username, account.role, minted_version, expires_at=kratos_session_ends,
    )
    max_age = int((expires - now).total_seconds())
    if max_age < _MIN_SESSION_SECONDS:
        # Only if KRATOS_SESSION_LIFESPAN_MIN is shorter than Kratos's own
        # lifespan. Ending the Kratos session makes the next attempt a
        # fresh sign-in, with a fresh auth_time, instead of a loop.
        _logger.warning("sign-in by %s: Kratos session too old (auth_time)", account.username)
        return fail(SIGN_IN_EXPIRED, subject, account)

    # The sys-admin's first sign-in ends first-run setup (§3.8). Before any
    # write: it waits for the setup lock, and a re-issue holding that lock
    # may need this account's row (an undetectable deadlock, as the lock is
    # on another connection).
    try:
        completed_setup = first_run.complete_on_sign_in(
            db, account, subject=subject, session_version=minted_version,
        )
    except first_run.SignInVoided:
        db.rollback()
        _logger.warning("sign-in by %s voided by a setup-code re-issue", account.username)
        return fail(SIGN_IN_EXPIRED, subject, account)
    amr = claims.get("amr")
    auth_events.record(
        db, auth_events.SIGNED_IN, account=account, actor=account.username,
        detail={"amr": amr} if isinstance(amr, list) else None,
    )
    db.commit()
    if completed_setup:
        try:
            first_run.after_completion(db)
            _logger.info("first-run setup complete: %s signed in", account.username)
        except Exception:
            # Setup is complete in the database; the gate here opens at the
            # next sys-admin sign-in, or a restart.
            _logger.exception("first-run setup complete, but the config reload failed")
    response = RedirectResponse(oidc.app_url(next_path), status_code=303)
    set_session_cookies(
        response,
        session_token=token,
        csrf_token=generate_csrf_token(),
        max_age_seconds=max_age,
    )
    set_oidc_idt_cookie(response, id_token, max_age)
    if state:
        clear_oidc_tx_cookie(response, state)
    _no_store(response)
    _logger.info("signed in: %s (%s)", account.username, account.role)
    return response


@router.get("/consent", include_in_schema=False)
def consent(
    consent_challenge: Optional[str] = None,
    db: Session = Depends(db_dep),
    hydra: HydraAdmin = Depends(get_hydra_admin),
) -> RedirectResponse:
    """Hydra's consent step (§2.2 step 5). Hydra asks even with
    `skip_consent`, so this accepts at once for our own client, granting
    only `openid` and naming the account in `preferred_username` (for logs
    and display; the callback goes by `sub`). Any other client is refused."""
    if not consent_challenge:
        return _login_error(SIGN_IN_FAILED)
    try:
        request = hydra.consent_request(consent_challenge)
        client_id = (request.get("client") or {}).get("client_id")
        if client_id != settings.OIDC_CLIENT_ID:
            _logger.warning("consent refused for client %r", client_id)
            redirect_to = hydra.reject_consent(consent_challenge, {
                "error": "consent_required",
                "error_description": "HapuTele signs in only to its own app.",
                "status_code": 403,
            })
        else:
            account = _account_for(db, request.get("subject"))
            redirect_to = hydra.accept_consent(consent_challenge, {
                "grant_scope": [s for s in request.get("requested_scope") or [] if s == "openid"],
                "grant_access_token_audience": [],
                "remember": True,
                "remember_for": 0,
                "session": (
                    {"id_token": {"preferred_username": account.username}} if account else {}
                ),
            })
    except ChallengeAlreadyHandled as exc:
        redirect_to = exc.redirect_to
    except HydraUnavailable as exc:
        _logger.warning("consent: Hydra unavailable: %s", exc)
        return _login_error(IDENTITY_UNAVAILABLE)
    except OidcError:
        return _login_error(SIGN_IN_EXPIRED)
    return _no_store(RedirectResponse(redirect_to, status_code=302))


@router.get("/logout/challenge", include_in_schema=False)
def logout_challenge(
    logout_challenge: Optional[str] = None,
    hydra: HydraAdmin = Depends(get_hydra_admin),
) -> RedirectResponse:
    """Hydra's logout step (§2.4). Hydra asks even with
    `skip_logout_consent`. Accepted only for a logout our own client
    started (POST /auth/logout's URL); Hydra then ends the Kratos session
    and lands on the post-logout URI."""
    login_page = oidc.app_url("/login")
    if not logout_challenge:
        return _no_store(RedirectResponse(login_page, status_code=303))
    try:
        request = hydra.logout_request(logout_challenge)
        client_id = (request.get("client") or {}).get("client_id")
        if request.get("rp_initiated") is True and client_id == settings.OIDC_CLIENT_ID:
            return _no_store(RedirectResponse(hydra.accept_logout(logout_challenge), status_code=302))
        _logger.warning("logout refused: rp_initiated=%r client=%r",
                        request.get("rp_initiated"), client_id)
        hydra.reject_logout(logout_challenge)
    except ChallengeAlreadyHandled as exc:
        return _no_store(RedirectResponse(exc.redirect_to, status_code=302))
    except HydraUnavailable as exc:
        _logger.warning("logout: Hydra unavailable: %s", exc)
        return _login_error(IDENTITY_UNAVAILABLE)
    except OidcError:
        pass
    return _no_store(RedirectResponse(login_page, status_code=303))


# ── Signing out and the current session ─────────────────────────────────


def _session_owner(request: Request) -> Optional[str]:
    """The username in the request's session cookie, if it's a token the
    app signed and it hasn't expired. Its `sv` isn't checked: a revoked
    session still signs out."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    try:
        return str(decode_token(token, typ=SESSION_TOKEN_TYPE)["sub"])
    except jwt.PyJWTError:
        return None


@router.post("/logout", response_model=LogoutOut, dependencies=[Depends(require_csrf)])
def logout(request: Request, response: Response, db: Session = Depends(db_dep)) -> LogoutOut:
    """Clear the app's cookies and return Hydra's logout URL (§2.4).

    The CSRF check keeps a cross-site attacker from forcibly signing the
    user out. A valid session is deliberately NOT required: a revoked one
    still has to be able to sign out. Otherwise it would get a 401, the
    frontend would go to /login, and the live Kratos session would sign
    the user straight back in.

    Recorded in the audit trail (§8.7) when the session cookie is the
    app's own and unexpired, revoked or not: then whose it was is known.
    A failure to record it is logged, and the sign-out goes ahead.
    """
    id_token = request.cookies.get(OIDC_IDT_COOKIE_NAME)
    username = _session_owner(request)
    if username is not None:
        _record_if_possible(db, auth_events.SIGNED_OUT, username=username, actor=username)
    clear_session_cookies(response)
    redirect_to = (
        oidc.end_session_url(id_token, secrets.token_urlsafe(16)) if id_token else None
    )
    return LogoutOut(redirectTo=redirect_to)


@router.get("/me", response_model=MeOut)
def me(user: CurrentUser = Depends(current_user)) -> MeOut:
    return MeOut(username=user.username, role=user.role)
