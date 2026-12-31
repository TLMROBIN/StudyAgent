from __future__ import annotations

import logging
import re
from time import perf_counter
from uuid import uuid4

from fastapi import Request
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from backend.observability import reset_request_id, set_request_id
from backend.services.metrics_service import observe_http_request, resolve_path_label

logger = logging.getLogger("studyagent.request")
_HISTORY_TRACE = re.compile(r"([0-9a-f]{32})\.([1-9][0-9]{0,5})")
_HISTORY_ROUTES = tuple(
    (re.compile(pattern), label) for pattern, label in (
        (r"/api/chat/history/[0-9]+", "conversation"),
        (r"/api/chat/attachments/[0-9]+", "attachment"),
        (r"/api/knowledge/documents/[0-9]+/assets/[^/]+", "knowledge_asset"),
        (r"/api/agent-roles/enabled", "agent_roles"),
        (r"/api/auth/me", "session_check"),
        (r"/api/auth/refresh", "token_refresh"),
        (r"/api/integration/v1/navigation/[^/]+", "campus_navigation"),
        (r"/api/integration/v1/conversations/[0-9]+/context", "campus_context"),
        (r"/api/integration/v1/conversations/[0-9]+/images/[^/]+", "campus_image"),
        (r"/api/chat/stream/[^/]+", "reply_resume"),
    )
)
_HISTORY_FAILURE_REASONS = {
    "Not authenticated": "missing_credentials",
    "Invalid token": "invalid_access_token",
    "Invalid token type": "invalid_access_token_type",
    "Token revoked": "access_token_revoked",
    "Token expired by password change": "password_changed",
    "Session superseded by another login": "session_superseded",
    "User unavailable": "user_unavailable",
    "Invalid refresh token": "invalid_refresh_token",
    "Refresh token expired": "refresh_token_expired",
    "Insufficient permissions": "permission_denied",
    "campus_session_invalidated": "campus_session_invalidated",
    "sso_expired": "sso_expired",
    "login_required": "login_required",
}


def remember_history_open_failure(request: Request, detail: object) -> None:
    if not getattr(request.state, "history_open_trace", None):
        return
    code = detail.get("error") if isinstance(detail, dict) else detail
    if isinstance(code, str):
        request.state.history_open_reason = _HISTORY_FAILURE_REASONS.get(code)


async def history_open_http_exception(request: Request, exc: HTTPException):
    remember_history_open_failure(request, exc.detail)
    return await http_exception_handler(request, exc)


def _log_history_open(request: Request, status: int, elapsed: float) -> None:
    trace = request.state.history_open_trace
    if not trace:
        return
    # Resolve before routing too, for example when the rate limiter returns a 429.
    route = next((label for pattern, label in _HISTORY_ROUTES if pattern.fullmatch(request.scope["path"])), None)
    if not route or (status < 400 and route not in ("conversation", "token_refresh")):
        return
    trace_id, sequence = trace.groups()
    default_reason = "rate_limited" if status == 429 else "http_error" if status >= 400 else "ok"
    reason = getattr(request.state, "history_open_reason", None) or default_reason
    logger.log(
        logging.WARNING if status >= 400 else logging.INFO,
        "history_open_request trace=%s step=%s route=%s status=%s reason=%s",
        trace_id, sequence, route, status, reason,
        extra={"request_id": f"{trace_id}.{sequence}", "duration_ms": round(elapsed * 1000, 2)},
    )


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request.state.request_id = request.headers.get("X-Request-ID") or str(uuid4())
        traces = request.headers.getlist("X-StudyAgent-History-Trace")
        request.state.history_open_trace = _HISTORY_TRACE.fullmatch(traces[0]) if len(traces) == 1 else None
        token = set_request_id(request.state.request_id)
        started = perf_counter()
        response = None

        try:
            response = await call_next(request)
            return response
        except Exception:
            duration_seconds = perf_counter() - started
            path = resolve_path_label(request)
            observe_http_request(request.method, path, 500, duration_seconds)
            _log_history_open(request, 500, duration_seconds)
            logger.exception(
                "request failed",
                extra={
                    "request_id": request.state.request_id,
                    "method": request.method,
                    "path": path,
                    "status_code": 500,
                    "duration_ms": round(duration_seconds * 1000, 2),
                    "client_ip": request.client.host if request.client else None,
                    "user_agent": request.headers.get("user-agent"),
                },
            )
            raise
        finally:
            if response is not None:
                duration_seconds = perf_counter() - started
                path = resolve_path_label(request)
                observe_http_request(request.method, path, response.status_code, duration_seconds)
                _log_history_open(request, response.status_code, duration_seconds)
                response.headers["X-Request-ID"] = request.state.request_id
                logger.info(
                    "request completed",
                    extra={
                        "request_id": request.state.request_id,
                        "method": request.method,
                        "path": path,
                        "status_code": response.status_code,
                        "duration_ms": round(duration_seconds * 1000, 2),
                        "client_ip": request.client.host if request.client else None,
                        "user_agent": request.headers.get("user-agent"),
                    },
                )
            reset_request_id(token)
