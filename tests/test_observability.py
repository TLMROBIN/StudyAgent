import asyncio
import json
import logging

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from backend.database import db_pool_scope, engine
from backend.middleware.auth import RequestContextMiddleware, history_open_http_exception
from backend.observability import JsonFormatter
from backend.services.metrics_service import db_pool_connection_hold_seconds, db_pool_connections_checked_out, render_metrics
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


def test_json_formatter_serializes_structured_fields():
    formatter = JsonFormatter()
    record = logging.LogRecord("studyagent.request", logging.INFO, __file__, 10, "request completed", (), None)
    record.request_id = "req-1"
    record.method = "GET"
    record.path = "/health"
    record.status_code = 200
    record.duration_ms = 12.5
    payload = json.loads(formatter.format(record))

    assert payload["request_id"] == "req-1"
    assert payload["method"] == "GET"
    assert payload["path"] == "/health"
    assert payload["status_code"] == 200
    assert payload["duration_ms"] == 12.5
    assert payload["timestamp"].endswith("+08:00")


def test_request_context_middleware_sets_request_id_header():
    middleware = RequestContextMiddleware(app=lambda scope, receive, send: None)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/ping",
        "raw_path": b"/ping",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 5000),
        "server": ("testserver", 80),
        "root_path": "",
        "app": None,
    }
    request = Request(scope)

    async def call_next(_request: Request):
        return JSONResponse({"status": "ok"})

    response = asyncio.run(middleware.dispatch(request, call_next))

    assert response.status_code == 200
    assert response.headers["X-Request-ID"]


def test_history_open_trace_reports_auth_failures_in_order_and_omits_request_data(caplog):
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    app.add_exception_handler(StarletteHTTPException, history_open_http_exception)

    @app.get("/api/chat/history/{conversation_id}")
    def history(conversation_id: int):
        return {"messages": []}

    @app.get("/api/chat/attachments/{attachment_id}")
    def attachment(attachment_id: int):
        raise HTTPException(401, detail={"error": "campus_session_invalidated", "message": "private text"})

    @app.post("/api/auth/refresh")
    def refresh():
        raise HTTPException(401, detail="Invalid refresh token")

    trace = "ab" * 16
    header = "X-StudyAgent-History-Trace"
    with TestClient(app) as client, caplog.at_level(logging.INFO, logger="studyagent.request"):
        assert client.get("/api/chat/history/713", headers={header: f"{trace}.1"}).status_code == 200
        denied = client.get(
            "/api/chat/attachments/221?name=private-query",
            headers={header: f"{trace}.2", "X-Request-ID": "private-request-id", "Authorization": "Bearer private-token"},
        )
        assert denied.status_code == 401
        assert denied.json()["detail"]["error"] == "campus_session_invalidated"
        assert client.post("/api/auth/refresh", headers={header: f"{trace}.3"}).status_code == 401
        assert client.get("/api/chat/attachments/221", headers={header: "not-a-trace"}).status_code == 401
        assert client.get("/api/unknown", headers={header: f"{trace}.4"}).status_code == 404

    records = [entry for entry in caplog.records if entry.getMessage().startswith("history_open_request")]
    assert [entry.getMessage().split(f"trace={trace} ", 1)[1] for entry in records] == [
        "step=1 route=conversation status=200 reason=ok",
        "step=2 route=attachment status=401 reason=campus_session_invalidated",
        "step=3 route=token_refresh status=401 reason=invalid_refresh_token",
    ]
    assert [entry.request_id for entry in records] == [f"{trace}.1", f"{trace}.2", f"{trace}.3"]
    rendered = "\n".join(JsonFormatter().format(entry) for entry in records)
    assert "private" not in rendered
    assert "/api/chat/history/713" not in rendered and "/api/chat/attachments/221" not in rendered


def test_chat_phase_latency_histograms_are_exported():
    payload, _ = render_metrics()
    metrics_text = payload.decode("utf-8")

    for metric_name in (
        "chat_image_understanding_seconds",
        "chat_rag_retrieval_seconds",
        "chat_intent_classify_seconds",
        "chat_queue_wait_seconds",
        "chat_suggested_replies_seconds",
    ):
        assert f"{metric_name}_count" in metrics_text


def test_pool_observation_tracks_the_checkout_scope_through_invalidation():
    scope = "test_pool"
    gauge = db_pool_connections_checked_out.labels(scope=scope)
    hold = db_pool_connection_hold_seconds.labels(scope=scope)
    before = gauge._value.get()
    observations = hold._sum.get()
    with db_pool_scope(scope), engine.connect() as connection:
        assert gauge._value.get() == before + 1
        connection.invalidate()
    assert gauge._value.get() == before
    assert hold._sum.get() > observations
