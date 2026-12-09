from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from sqlalchemy import select

from ..config import settings
from ..deps import CurrentUser, current_user, db_dep, require_csrf
from ..errors import forbidden, unauthorized
from ..models import Account, Doctor
from ..schemas import LoginIn, LoginOut, MeOut
from ..security import (
    clear_session_cookies,
    create_token,
    generate_csrf_token,
    set_session_cookies,
    verify_password,
)


router = APIRouter(prefix="/auth", tags=["auth"])

# Stable machine code; the user-facing sentence lives in the frontend's
# error-codes table. Same code for "no such account", "wrong password", and
# "wrong role" so the response can't be used to enumerate usernames.
INVALID_CREDENTIALS = "invalid_credentials"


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


@router.post("/login", response_model=LoginOut)
def login(
    payload: LoginIn,
    response: Response,
    db: Session = Depends(db_dep),
) -> LoginOut:
    account = db.get(Account, payload.username)
    # Accounts created since #220 have no local password: theirs is in
    # Kratos, and they sign in through it once #221 lands.
    if (
        not account
        or account.password is None
        or not verify_password(payload.password, account.password)
    ):
        raise unauthorized(INVALID_CREDENTIALS)
    if payload.role and payload.role != account.role:
        raise unauthorized(INVALID_CREDENTIALS)

    # Checked AFTER password verification: an attacker who doesn't know the
    # password gets the generic invalid_credentials code either way, while
    # the legitimate owner sees why they can't get in.
    post_login_gate(db, account)

    token, expires = create_token(account.username, account.role, account.session_version)
    set_session_cookies(
        response,
        session_token=token,
        csrf_token=generate_csrf_token(),
        max_age_seconds=settings.JWT_EXPIRE_MIN * 60,
    )
    return LoginOut(username=account.username, role=account.role, expiresAt=expires)


@router.post("/logout", status_code=204, dependencies=[Depends(require_csrf)])
def logout(response: Response) -> Response:
    # The CSRF check keeps a cross-site attacker from forcibly signing the
    # user out. A valid session is deliberately NOT required: a revoked one
    # still has to be able to clear its cookies, or the browser would keep
    # sending a dead token. We mutate the response object we received so
    # FastAPI returns the cleared cookies; returning a model would discard
    # the headers we just set.
    clear_session_cookies(response)
    response.status_code = 204
    return response


@router.get("/me", response_model=MeOut)
def me(user: CurrentUser = Depends(current_user)) -> MeOut:
    return MeOut(username=user.username, role=user.role)
