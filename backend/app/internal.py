"""The internal listener: Kratos's calls into the app (plan §2.7, §5.2(q)).

A second ASGI app, served on port 8001 next to the public API by
`app.serve`, in the same process. It carries only `routers/internal_hooks`
(Kratos's webhook and courier) and a health check.

It must never be reachable from outside the deployment:
- Caddy proxies `/api/*` to `api:8000` only and has no route to 8001
  (deployment/ansible/templates/Caddyfile.j2);
- neither compose file publishes 8001;
- the public app has no `/internal` routes, so a mistake in the proxy rules
  can't expose these either.
Phase 3 also binds it to the `ory_admin` network's address only
(INTERNAL_HOST), so Caddy's network can't reach it at all.

No setup gate: Kratos only calls about identities the app created, and the
calls must work while the sys-admin's first sign-in is pending (§3.8).
No CORS and no docs: nothing but Kratos calls it.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse

from .database import SessionLocal
from .middleware.request_id import REQUEST_ID_HEADER, RequestIdMiddleware
from .routers import internal_hooks
from .services.identity import IdentityUnavailable
from .services.system_config import load_system_config


_logger = logging.getLogger("haputele.internal")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Mail templates read the institute's name from the system config.
    db = SessionLocal()
    try:
        load_system_config(db)
    except Exception:
        _logger.exception("internal listener: system config not loaded")
    finally:
        db.close()
    yield


def _rid(request: Request) -> str:
    return getattr(request.state, "request_id", None) or "-"


def _error(request: Request, status: int, body: dict) -> JSONResponse:
    rid = _rid(request)
    return JSONResponse(
        status_code=status,
        content={"detail": {**body, "requestId": rid}},
        headers={REQUEST_ID_HEADER: rid},
    )


async def _http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, dict) else {"error": str(exc.detail)}
    return _error(request, exc.status_code, detail)


async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Never echo the input: a courier body carries a recovery code, and
    # Kratos logs the start of a failed response.
    errors = [{"loc": list(e.get("loc", ())), "type": e.get("type")} for e in exc.errors()]
    return _error(request, 422, {"error": "validation_failed", "errors": errors})


async def _identity_unavailable(request: Request, exc: Exception) -> JSONResponse:
    _logger.warning("identity provider unavailable: %s", exc)
    return _error(request, 503, {"error": "identity_unavailable"})


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    _logger.exception("unhandled exception while serving %s %s", request.method, request.url.path)
    return _error(request, 500, {"error": "internal_error"})


def create_internal_app() -> FastAPI:
    app = FastAPI(
        title="HapuTele internal listener",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(RequestIdMiddleware)
    app.add_exception_handler(HTTPException, _http_exception)
    app.add_exception_handler(RequestValidationError, _validation)
    app.add_exception_handler(IdentityUnavailable, _identity_unavailable)
    app.add_exception_handler(Exception, _unhandled)
    app.include_router(internal_hooks.router)

    @app.get("/health", include_in_schema=False)
    def health() -> dict:
        return {"status": "ok"}

    return app


app = create_internal_app()
