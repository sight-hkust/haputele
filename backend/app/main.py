import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse

from .config import settings
from .database import SessionLocal
from .middleware.request_id import REQUEST_ID_HEADER, RequestIdMiddleware
from .middleware.setup_gate import SetupRequiredMiddleware
from .observability import configure_logging
from .security import CSRF_HEADER_NAME
from .schemas import ApiErrorResponse, HealthOut
from .routers import (
    accounts,
    appointments,
    attachments,
    auth,
    availability,
    capture,
    consultations,
    doctors,
    doctor_onboarding,
    exports,
    institutions,
    kratos_session,
    livekit_webhook,
    patients,
    preconsult,
    queue,
    resend_webhook,
    setup,
    sso,
    summary,
    sysadmin,
)
from .services.accounts import EmailRequired, EmailTaken
from .services import oidc
from .services.health_probe import STATUS_ERROR, run_full_probe
from .services.identity import IdentityConflict, IdentityUnavailable
from .services.storage import ensure_bucket
from .services.system_config import load_system_config
from .version import BUILD_DATE, COMMIT, VERSION, hostname, uptime_seconds


_logger = logging.getLogger("haputele")
_COMMON_ERROR_RESPONSES = {
    400: {"model": ApiErrorResponse, "description": "Bad request"},
    401: {"model": ApiErrorResponse, "description": "Authentication required"},
    403: {"model": ApiErrorResponse, "description": "Forbidden"},
    404: {"model": ApiErrorResponse, "description": "Not found"},
    409: {"model": ApiErrorResponse, "description": "Conflict"},
    422: {"model": ApiErrorResponse, "description": "Validation failed"},
    500: {"model": ApiErrorResponse, "description": "Internal server error"},
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    db = SessionLocal()
    try:
        load_system_config(db)
    finally:
        db.close()
    ensure_bucket()
    oidc.warn_about_dev_redirect()
    yield


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or "-"


async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Inject `requestId` into the standard `{"detail": {...}}` error envelope.

    Endpoints raise via the helpers in `errors.py`, which set detail to a dict
    like `{"error": "doctor_slot_taken"}`. We splice the request id alongside
    so the client receives a single self-contained correlation token.
    """
    rid = _request_id(request)
    detail = exc.detail
    if isinstance(detail, dict):
        body: dict = {**detail, "requestId": rid}
    elif isinstance(detail, str):
        body = {"error": detail, "requestId": rid}
    else:
        body = {"error": "http_error", "detail": detail, "requestId": rid}
    headers = dict(exc.headers or {})
    headers[REQUEST_ID_HEADER] = rid
    return JSONResponse(status_code=exc.status_code, content={"detail": body}, headers=headers)


# Request fields that carry a secret: the first-run setup token in each
# /setup request body, and the capture and onboarding links' tokens in
# their paths. The app takes no passwords (D28).
_SECRET_FIELD_NAMES = frozenset({"token"})


def _redact_secret_inputs(errors: list) -> list:
    """Blank secrets in the echoed `input` values.

    Pydantic reports the offending value under `input` so a client can
    highlight it. For a secret that means the 422 body repeats it, and it
    lands in browser devtools, proxy logs and any error-reporting sink, so
    the redaction belongs here rather than at each call site.

    Two ways a secret gets echoed: as the offending value itself (`loc`
    names a secret field, at any depth), or inside it, when the error is
    about a whole object (a missing field's `input` is the object that
    lacks it, the setup token included). Both are blanked.

    Only RequestValidationError needs this. Our own `unprocessable(...)`
    422s never carry the submitted value at all.
    """
    redacted = []
    for err in errors:
        loc = err.get("loc") or ()
        if any(isinstance(part, str) and part in _SECRET_FIELD_NAMES for part in loc):
            err = {**err, "input": "<redacted>"}
        elif "input" in err:
            err = {**err, "input": _scrub(err["input"])}
        redacted.append(err)
    return redacted


def _scrub(value: Any) -> Any:
    """`value` with every secret-named key's value blanked, at any depth."""
    if isinstance(value, dict):
        return {
            k: "<redacted>" if k in _SECRET_FIELD_NAMES else _scrub(v) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    return value


async def _validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    rid = _request_id(request)
    # exc.errors() can carry non-JSON-serialisable bits: when a field/model
    # validator raises ValueError, Pydantic stashes the exception object under
    # ctx["error"]. Passing that straight to JSONResponse would blow up inside
    # the error handler (500 instead of a clean 422). jsonable_encoder walks the
    # structure and stringifies any Exception, mirroring FastAPI's own default
    # validation handler.
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "error": "validation_failed",
                "errors": jsonable_encoder(
                    _redact_secret_inputs(exc.errors()),
                    custom_encoder={Exception: str},
                ),
                "requestId": rid,
            },
        },
        headers={REQUEST_ID_HEADER: rid},
    )


def _error(request: Request, status_code: int, code: str) -> JSONResponse:
    rid = _request_id(request)
    return JSONResponse(
        status_code=status_code,
        content={"detail": {"error": code, "requestId": rid}},
        headers={REQUEST_ID_HEADER: rid},
    )


async def _identity_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    """Kratos didn't answer an account write (services/identity.py). The
    app's side of a revocation is already committed by then (plan §3.4),
    so retrying is safe."""
    _logger.warning("identity provider unavailable: %s", exc)
    return _error(request, 503, "identity_unavailable")


async def _email_taken_handler(request: Request, exc: Exception) -> JSONResponse:
    """A taken email the router didn't map itself; routers on the doctor
    paths answer 409 `email_already_used` instead."""
    return _error(request, 422, "email_taken")


async def _email_required_handler(request: Request, exc: Exception) -> JSONResponse:
    """An account without a login email (created before 0020) can't be
    given an identity until it has one."""
    return _error(request, 422, "email_required")


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    rid = _request_id(request)
    _logger.exception(
        "unhandled exception while serving %s %s",
        request.method, request.url.path,
    )
    return JSONResponse(
        status_code=500,
        content={"detail": {"error": "internal_error", "requestId": rid}},
        headers={REQUEST_ID_HEADER: rid},
    )


def create_app() -> FastAPI:
    configure_logging()

    app = FastAPI(
        title="HapuTele API",
        version="0.1.0",
        lifespan=lifespan,
        responses=_COMMON_ERROR_RESPONSES,
    )

    # Starlette wraps middleware last-added-first, so on entry the order is
    # RequestId → SetupGate → CORS → app, and the reverse on exit. RequestId
    # is outermost so every response (including SetupGate short-circuits and
    # CORS preflight replies) gets an X-Request-ID header and a tagged log
    # line. CORS is innermost so its headers ride on the actual app response.
    #
    # Cookies + credentials mode forbid wildcard origins (browsers ignore
    # `Access-Control-Allow-Origin: *` when credentials=true). When the
    # frontend shares an origin via the /api rewrite, CORS_ALLOW_ORIGINS
    # stays empty and the middleware is effectively a no-op for browser
    # requests; populate it only when the API is reached cross-origin.
    cors_origins = [
        o.strip() for o in settings.CORS_ALLOW_ORIGINS.split(",") if o.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", CSRF_HEADER_NAME],
        expose_headers=[REQUEST_ID_HEADER],
    )
    app.add_middleware(SetupRequiredMiddleware)
    app.add_middleware(RequestIdMiddleware)

    app.add_exception_handler(HTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    app.add_exception_handler(IdentityUnavailable, _identity_unavailable_handler)
    app.add_exception_handler(IdentityConflict, _email_taken_handler)
    app.add_exception_handler(EmailTaken, _email_taken_handler)
    app.add_exception_handler(EmailRequired, _email_required_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    app.include_router(setup.router)
    app.include_router(sysadmin.router)
    app.include_router(accounts.router)
    app.include_router(institutions.router)
    app.include_router(auth.router)
    app.include_router(sso.router)
    app.include_router(kratos_session.router)
    app.include_router(doctors.router)
    app.include_router(patients.router)
    app.include_router(appointments.router)
    app.include_router(availability.doctor_router)
    app.include_router(availability.flat_router)
    app.include_router(preconsult.router)
    app.include_router(attachments.router)
    app.include_router(capture.router)
    app.include_router(consultations.appts_router)
    app.include_router(consultations.cons_router)
    app.include_router(queue.router)
    app.include_router(summary.router)
    app.include_router(exports.router)
    app.include_router(livekit_webhook.router)
    app.include_router(resend_webhook.router)
    app.include_router(doctor_onboarding.router)

    @app.get(
        "/health",
        tags=["meta"],
        # exclude_unset keeps the wire honest: the plain probe must not
        # grow a `dependencies` key, and a not_configured dependency must
        # not grow `latency_ms` (nothing was probed — see
        # services/health_probe.py). Without it FastAPI injects the
        # HealthOut field defaults into every response.
        response_model_exclude_unset=True,
        response_model=HealthOut,
        responses={503: {"model": HealthOut, "description": "Dependency degraded"}},
    )
    def health(response: Response, full: bool = False) -> dict:
        """Liveness probe — process identity only, no dependency is touched,
        so it stays green while Postgres/S3 are down (that is what restart
        policies and load balancers should watch).

        `?full=true` switches to a readiness probe: db / s3 / livekit are
        actively checked (concurrently, ~2s cap each) and the response
        carries a `dependencies` block. Any configured dependency failing →
        status "degraded" + 503, so the endpoint can back a real
        healthcheck. See services/health_probe.py.
        """
        body = {
            "status": "ok",
            "uptime": round(uptime_seconds(), 3),
            "version": VERSION,
            "build_date": BUILD_DATE,
            "hostname": hostname(),
            "commit": COMMIT,
        }
        if full:
            body.update(run_full_probe())
            failing = any(d["status"] == STATUS_ERROR for d in body["dependencies"].values())
            if failing:
                body["status"] = "degraded"
                response.status_code = 503
        return body

    return app


app = create_app()
