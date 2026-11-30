"""Private input-decision records for weekly evaluation, without student content."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from backend.config import get_settings

logger = logging.getLogger(__name__)
AUDIT_DIRECTORY = Path("data/topic-decisions")
RETENTION_DAYS = 35
_prepared_day: str | None = None


def _key(value: str) -> str:
    secret = get_settings().jwt_secret_key.encode()
    return hmac.new(secret, ("topic-decision-v1|" + value).encode(), hashlib.sha256).hexdigest()


def log_topic_decision(
    *, subject: str, question: str, allowed: bool, reason: str,
    models: dict | None, started: float, request_id: str | None,
    user_id: int, conversation_id: int | None, has_image: bool,
) -> None:
    """Audit failures must leave the normal classification result usable."""
    global _prepared_day
    now = datetime.now(UTC)
    day = now.date().isoformat()
    trace = models or {}
    source = trace.get("source", "rule")
    if reason == "topic_model_academic":
        source = "laya"
    if reason == "topic_classifier_unavailable":
        source = "unavailable"
    fields = (
        "input_kind", "laya_version", "laya_score", "laya_threshold", "laya_kind",
        "laya_status", "laya_elapsed_ms", "classifier_called",
        "classifier_model_key", "classifier_model",
    )
    entry = {
        "schema": 1,
        "time": now.isoformat(),
        "event_key": _key(f"request|{user_id}|{request_id}") if request_id else uuid4().hex,
        "conversation_key": _key(f"conversation|{conversation_id}") if conversation_id is not None else None,
        "text_key": _key(subject + "|" + "".join(question.split()).lower()),
        "subject": subject,
        "has_image": has_image,
        "allowed": allowed,
        "reason": reason,
        "source": source,
        "candidate": (
            reason.startswith("topic_") or "laya_status" in trace
            or trace.get("source") in {"cache", "classifier"}
        ),
        "elapsed_ms": round((perf_counter() - started) * 1000, 3),
        **{field: trace[field] for field in fields if field in trace},
    }
    try:
        AUDIT_DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _prepared_day != day:
            cutoff = (now - timedelta(days=RETENTION_DAYS)).date().isoformat()
            for path in AUDIT_DIRECTORY.glob("????-??-??.jsonl"):
                if path.stem < cutoff:
                    path.unlink(missing_ok=True)
            _prepared_day = day
        payload = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        descriptor = os.open(AUDIT_DIRECTORY / f"{day}.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if os.write(descriptor, payload) != len(payload):
                logger.error("topic_decision_audit_partial_write")
        finally:
            os.close(descriptor)
    except OSError:
        logger.error("topic_decision_audit_write_failed")
