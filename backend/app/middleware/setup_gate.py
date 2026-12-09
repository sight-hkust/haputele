"""Setup gate (plan §3.8). Runs before auth.

Always open: /health, /docs(/*), /redoc(/*), /openapi.json, and the
provider webhooks.

unclaimed (no sys-admin yet):
  - /setup/*: open
  - everything else: 409 {"detail": {"error": "setup_required"}}

claimed (the sys-admin is named, and hasn't signed in yet):
  - /setup/*: open; the setup token still works
  - /auth/*: open, so the sys-admin can sign in through Kratos and Hydra
    (the callback completes setup)
  - everything else: 409 setup_required

ready:
  - /setup/status: open (lets the frontend pick its first screen)
  - other /setup/*: 409 {"detail": {"error": "setup_already_completed"}}
  - everything else: open (normal per-route auth applies)

The Kratos webhooks are on the internal listener (app/internal.py), which
has no gate: a password chosen while claimed is still recorded.
"""
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from .request_id import REQUEST_ID_HEADER
from ..services.system_config import get_system_config


_ALWAYS_OPEN_EXACT = {
    "/health",
    "/openapi.json",
    "/livekit/webhook",
    "/resend/webhook",
}
_ALWAYS_OPEN_PREFIXES = ("/docs", "/redoc")


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _is_always_open(path: str) -> bool:
    return path in _ALWAYS_OPEN_EXACT or any(_under(path, p) for p in _ALWAYS_OPEN_PREFIXES)


def _gate_error(request: Request, code: str) -> JSONResponse:
    """Short-circuit error response that still carries the per-request id.

    RequestIdMiddleware wraps this middleware, so `request.state.request_id`
    is set; we copy it into the body and header so this 409 stays consistent
    with the FastAPI exception-handler error envelope downstream.
    """
    rid = getattr(request.state, "request_id", None) or "-"
    return JSONResponse(
        status_code=409,
        content={"detail": {"error": code, "requestId": rid}},
        headers={REQUEST_ID_HEADER: rid},
    )


class SetupRequiredMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        if _is_always_open(path):
            return await call_next(request)

        state = get_system_config().state
        if state == "ready":
            if _under(path, "/setup") and path != "/setup/status":
                return _gate_error(request, "setup_already_completed")
            return await call_next(request)

        if _under(path, "/setup"):
            return await call_next(request)
        if state == "claimed" and _under(path, "/auth"):
            return await call_next(request)
        return _gate_error(request, "setup_required")
