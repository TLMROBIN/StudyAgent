from __future__ import annotations

from threading import Lock

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from starlette.requests import Request

chat_request_total = Counter("chat_request_total", "Total chat requests")
CHAT_LATENCY_BUCKETS = (*Histogram.DEFAULT_BUCKETS[:-1], 15, 30, 60, 120, 300, float("inf"))
chat_first_token_seconds = Histogram("chat_first_token_seconds", "Latency until first streamed token", buckets=CHAT_LATENCY_BUCKETS)
chat_full_response_seconds = Histogram("chat_full_response_seconds", "Full response including persistence and suggestions", buckets=CHAT_LATENCY_BUCKETS)
chat_body_completed_seconds = Histogram("chat_body_completed_seconds", "Latency until persisted answer body is ready", buckets=CHAT_LATENCY_BUCKETS)
chat_history_load_seconds = Histogram("chat_history_load_seconds", "Conversation and attachment history load latency")
chat_output_validation_seconds = Histogram("chat_output_validation_seconds", "Per-segment full answer validation latency")
chat_rag_session_cache_total = Counter("chat_rag_session_cache_total", "RAG session cache outcomes", ["result"])
chat_rag_fallback_total = Counter("chat_rag_fallback_total", "RAG database fallback invocations")
chat_image_understanding_seconds = Histogram(
    "chat_image_understanding_seconds",
    "Chat image understanding latency",
    buckets=CHAT_LATENCY_BUCKETS,
)
chat_rag_retrieval_seconds = Histogram("chat_rag_retrieval_seconds", "Chat RAG retrieval latency")
chat_intent_classify_seconds = Histogram(
    "chat_intent_classify_seconds",
    "Chat teaching-mode intent classification latency",
)
chat_queue_wait_seconds = Histogram("chat_queue_wait_seconds", "Chat LLM queue wait latency")
chat_suggested_replies_seconds = Histogram(
    "chat_suggested_replies_seconds",
    "Chat suggested replies generation latency",
)
chat_role_resolution_seconds = Histogram("chat_role_resolution_seconds", "Chat teaching-role resolution latency")
chat_role_request_total = Counter(
    "chat_role_request_total",
    "Chat teaching-role resolution outcomes",
    ["status"],
)
chat_stream_disconnect_total = Counter("chat_stream_disconnect_total", "Disconnected chat streams")
db_pool_connections_checked_out = Gauge(
    "db_pool_connections_checked_out", "Database connections currently checked out", ["scope"],
)
db_pool_connection_hold_seconds = Histogram(
    "db_pool_connection_hold_seconds", "Time between database connection checkout and return",
    ["scope"], buckets=CHAT_LATENCY_BUCKETS,
)
chat_background_ready_wait_seconds = Histogram(
    "chat_background_ready_wait_seconds", "HTTP wait for background chat to become ready",
    ["request_transaction_open"], buckets=CHAT_LATENCY_BUCKETS,
)
chat_background_generation_conflict_age_seconds = Histogram(
    "chat_background_generation_conflict_age_seconds",
    "Age of the existing job when a new chat is rejected", ["phase"], buckets=CHAT_LATENCY_BUCKETS,
)
chat_stream_safety_rewrite_total = Counter(
    "chat_stream_safety_rewrite_total",
    "Stream responses rewritten due to unsafe output",
    ["reason"],
)
llm_stream_provider_failure_total = Counter(
    "llm_stream_provider_failure_total",
    "LLM streaming provider failures before fallback or retry",
    ["provider", "model_key", "reason"],
)
llm_stream_fallback_total = Counter(
    "llm_stream_fallback_total",
    "LLM streaming requests served by fallback text",
    ["model_key", "reason"],
)
llm_quota_denied_total = Counter(
    "llm_quota_denied_total",
    "LLM quota reservations denied",
    ["model_key", "billing_mode", "reason"],
)
llm_quota_reserved_total = Counter(
    "llm_quota_reserved_total",
    "LLM quota reservations accepted",
    ["model_key", "billing_mode"],
)
llm_usage_recorded_total = Counter(
    "llm_usage_recorded_total",
    "LLM usage events persisted",
    ["model_key", "billing_mode", "source"],
)
chat_image_understanding_total = Counter(
    "chat_image_understanding_total",
    "Chat image understanding results",
    ["source", "confidence"],
)
chat_fact_mode_total = Counter("chat_fact_mode_total", "Fact-mode direct answers", ["subject"])
chat_intent_classify_total = Counter(
    "chat_intent_classify_total",
    "Subject teaching-mode intent classification outcomes",
    ["result"],
)
# 话题安全分类（输入候选 + 输出抽检）。llm_fallback/llm_invalid 升高说明分类器不可用，
# 而不是学生集体跑题；与 chat_stream_safety_rewrite_total{reason} 配合区分两者。
chat_topic_classify_total = Counter(
    "chat_topic_classify_total",
    "Topic safety classification outcomes",
    ["result"],
)
chat_topic_provider_requests_total = Counter(
    "chat_topic_provider_requests_total", "Remote input classification provider requests",
    ["provider", "model_key", "result"],
)
chat_topic_provider_tokens_total = Counter(
    "chat_topic_provider_tokens_total", "Provider-reported tokens for remote input classification",
    ["provider", "model_key", "kind"],
)
# 本地话题模型：result=ok/timeout/error；agreement 仅 shadow 模式记录与 LLM 判定是否一致。
chat_topic_model_total = Counter(
    "chat_topic_model_total",
    "Local topic model calls",
    ["mode", "kind", "result"],
)
chat_topic_model_agreement_total = Counter(
    "chat_topic_model_agreement_total",
    "Shadow comparison between local topic model band and LLM verdict",
    ["kind", "model_band", "llm_verdict"],
)
chat_topic_model_seconds = Histogram(
    "chat_topic_model_seconds",
    "Local topic model latency",
    buckets=(0.01, 0.02, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0),
)
chat_practice_review_total = Counter("chat_practice_review_total", "Practice answer review turns", ["subject"])
incentive_events_total = Counter(
    "incentive_events_total",
    "Student incentive ledger events persisted",
    ["event_type", "awarded"],
)
chat_image_vision_call_failures_total = Counter(
    "chat_image_vision_call_failures_total",
    "Vision model calls failed during chat image understanding",
    ["reason"],
)
sse_active_connections = Gauge("sse_active_connections", "Active SSE connections")
llm_queue_depth = Gauge("llm_queue_depth", "Current chat waiting queue depth")
filter_blocked_total = Counter("filter_blocked_total", "Blocked non-subject requests")
guidance_stage_total = Counter("guidance_stage_total", "Guidance stage count", ["stage"])
celery_task_duration_seconds = Histogram("celery_task_duration_seconds", "Knowledge ingest task duration")
http_request_total = Counter("http_request_total", "Total HTTP requests", ["method", "path", "status_code"])
http_request_duration_seconds = Histogram("http_request_duration_seconds", "HTTP request latency", ["method", "path"])
rate_limit_rejected_total = Counter("rate_limit_rejected_total", "Rate-limited HTTP requests", ["path"])
chat_cache_hit_total = Counter("chat_cache_hit_total", "Hot question cache hits")
chat_cache_miss_total = Counter("chat_cache_miss_total", "Hot question cache misses")
cache_hit_rate = Gauge("cache_hit_rate", "Hot question cache hit rate")

_cache_lookup_lock = Lock()
_cache_hits = 0
_cache_lookups = 0


def resolve_path_label(request: Request) -> str:
    route = request.scope.get("route")
    for attr in ("path_format", "path"):
        value = getattr(route, attr, None)
        if value:
            return str(value)
    # 未匹配路由时不能用原始 URL 做标签，否则随机路径可无限制造时间序列
    return "unmatched"


def observe_http_request(method: str, path: str, status_code: int, duration_seconds: float) -> None:
    normalized_path = path or "unknown"
    normalized_method = method.upper() if method else "UNKNOWN"
    http_request_total.labels(method=normalized_method, path=normalized_path, status_code=str(status_code)).inc()
    http_request_duration_seconds.labels(method=normalized_method, path=normalized_path).observe(duration_seconds)


def record_rate_limit_rejection(path: str) -> None:
    rate_limit_rejected_total.labels(path=path or "unknown").inc()


def record_chat_cache_lookup(hit: bool) -> None:
    global _cache_hits, _cache_lookups

    with _cache_lookup_lock:
        _cache_lookups += 1
        if hit:
            _cache_hits += 1
            chat_cache_hit_total.inc()
        else:
            chat_cache_miss_total.inc()
        cache_hit_rate.set(_cache_hits / _cache_lookups if _cache_lookups else 0.0)


def render_metrics() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
