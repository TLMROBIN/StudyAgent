import asyncio
import json
import logging

from backend.database import db_pool_scope, engine
from backend.middleware.auth import RequestContextMiddleware
from backend.observability import JsonFormatter
from backend.services.metrics_service import db_pool_connection_hold_seconds, db_pool_connections_checked_out, render_metrics
from starlette.requests import Request
from starlette.responses import JSONResponse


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
