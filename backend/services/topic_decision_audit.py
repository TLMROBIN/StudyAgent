"""Private, correlated input decisions and frozen review evidence."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from functools import lru_cache
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import tempfile
from time import perf_counter
from uuid import uuid4

from scripts.topic_model.topic_model_common import format_input

logger = logging.getLogger(__name__)
AUDIT_DIRECTORY = Path(os.environ.get("TOPIC_DECISION_AUDIT_DIR") or "data/topic-decisions")
RETENTION_DAYS = 35
_prepared_day: str | None = None
_review_context: ContextVar[dict | None] = ContextVar("topic_review_context", default=None)


def _key(value: str) -> str:
    # Publish a complete key atomically. It survives JWT rotations and restarts.
    AUDIT_DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = AUDIT_DIRECTORY / ".correlation-key"
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=AUDIT_DIRECTORY, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(os.urandom(32))
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
    secret = path.read_bytes()
    if len(secret) != 32:
        raise OSError("invalid audit correlation key")
    return hmac.new(secret, ("topic-decision-v2|" + value).encode(), hashlib.sha256).hexdigest()


@contextmanager
def capture_topic_context():
    context: dict = {}
    token = _review_context.set(context)
    try:
        yield context
    finally:
        _review_context.reset(token)


def record_topic_context(**fields) -> None:
    context = _review_context.get()
    if context is not None:
        context.update(deepcopy(fields))


def _append(entry: dict, *, private: bool = False) -> bool:
    global _prepared_day
    now = datetime.now(UTC)
    day = now.date().isoformat()
    directory = AUDIT_DIRECTORY / "review" if private else AUDIT_DIRECTORY
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _prepared_day != day:
            cutoff = (now - timedelta(days=RETENTION_DAYS)).date().isoformat()
            for folder in (AUDIT_DIRECTORY, AUDIT_DIRECTORY / "review"):
                for path in folder.glob("????-??-??.jsonl"):
                    if path.stem < cutoff:
                        path.unlink(missing_ok=True)
            _prepared_day = day
        record = {"schema": 2, "time": now.isoformat(), **entry}
        payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        descriptor = os.open(directory / f"{day}.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            remaining = memoryview(payload)
            while remaining:
                written = os.write(descriptor, remaining)
                if not written:
                    raise OSError("short audit write")
                remaining = remaining[written:]
        finally:
            os.close(descriptor)
        return True
    except OSError:
        logger.error("topic_decision_audit_write_failed")
        return False


def start_topic_audit(*, user_id: int, request_id: str | None) -> dict:
    attempt = {"attempt_id": uuid4().hex, "_started": perf_counter()}
    try:
        attempt["event_key"] = _key(f"request|{user_id}|{request_id}") if request_id else uuid4().hex
        attempt["_recorded"] = _append({**_identity(attempt), "phase": "request_start"})
    except OSError:
        logger.error("topic_decision_audit_write_failed")
        attempt["_recorded"] = False
    return attempt


def _identity(attempt: dict) -> dict:
    return {k: attempt[k] for k in ("attempt_id", "event_key") if k in attempt}


def _redact(value, redactor):
    if isinstance(value, str):
        return redactor(value)
    if isinstance(value, list):
        return [_redact(item, redactor) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item, redactor) for key, item in value.items()}
    return value


@lru_cache(maxsize=1)
def _pipeline_fingerprint() -> str:
    root = Path(__file__).resolve().parents[2]
    paths = (
        "backend/routers/chat.py", "backend/services/intent_classify_service.py",
        "backend/services/filter_service.py", "backend/services/topic_model_service.py",
        "backend/services/topic_guard.py", "backend/services/consultation_guard.py",
    )
    return hashlib.sha256(b"".join((root / path).read_bytes() for path in paths)).hexdigest()


def _save_rules(rules: dict) -> str:
    payload = json.dumps(rules, ensure_ascii=False, sort_keys=True).encode()
    version = hashlib.sha256(payload).hexdigest()
    directory = AUDIT_DIRECTORY / "rules"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{version}.json"
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
    return version


def log_topic_decision(
    *, subject: str, question: str, allowed: bool, reason: str,
    models: dict | None, started: float, request_id: str | None,
    user_id: int, conversation_id: int | None, has_image: bool,
    attempt: dict | None = None, context: dict | None = None,
    redactor=None, rules: dict | None = None,
) -> None:
    trace = models or {}
    source = trace.get("source", "rule")
    if reason == "topic_model_academic":
        source = "laya"
    if reason == "topic_classifier_unavailable":
        source = "unavailable"
    fields = (
        "input_kind", "laya_version", "laya_score", "laya_threshold", "laya_kind",
        "laya_status", "laya_elapsed_ms", "classifier_called", "classifier_model_key",
        "classifier_model", "classifier_prompt_hash", "contextual_model_eligible",
        "previous_source",
    )
    try:
        attempt = attempt if attempt is not None else start_topic_audit(user_id=user_id, request_id=request_id)
        record = {
            **_identity(attempt), "phase": "input_decision",
            "conversation_key": _key(f"conversation|{conversation_id}") if conversation_id is not None else None,
            "text_key": _key(subject + "|" + "".join(question.split()).lower()),
            "subject": subject, "has_image": has_image, "allowed": allowed, "reason": reason,
            "source": source,
            "candidate": (
                reason.startswith("topic_") or "laya_status" in trace
                or trace.get("source") in {"cache", "classifier"}
            ),
            "elapsed_ms": round((perf_counter() - started) * 1000, 3),
            "pipeline_fingerprint": _pipeline_fingerprint(),
            "rules_version": _save_rules(rules or {}),

            **{field: trace[field] for field in fields if field in trace},
        }
        # The public decision file contains only hashes and operational metadata.
        # Evidence has a separate permission-restricted file and explicit truncation.
        if context is not None and redactor is not None:
            evidence = {"question": question, **context}
            wire = context.get("laya_payload")
            if wire is not None:
                state = format_input(wire["subject"], wire["text"], wire.get("context"), wire.get("kind", "input"))
                record["model_input_key"] = _key("laya-input|" + "".join(state.split()).lower())
            record["context_key"] = _key(json.dumps(evidence, ensure_ascii=False, sort_keys=True))
            snapshot_ok = _append({
                **_identity(attempt), "phase": "review_snapshot",
                "context_key": record["context_key"],
                "evidence": _redact(evidence, redactor),
                "redaction_limit_per_field": 6000,
                "has_truncated_field": _has_long_string(evidence),
            }, private=True)
            record["snapshot_saved"] = snapshot_ok
        attempt["_decision_recorded"] = _append(record)
    except OSError:
        logger.error("topic_decision_audit_write_failed")


def _has_long_string(value) -> bool:
    if isinstance(value, str):
        return len(value) > 6000
    if isinstance(value, dict):
        return any(_has_long_string(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_long_string(item) for item in value)
    return False


def bind_topic_message(
    attempt: dict, *, conversation_id: int | None, message_id: int | None,
    conversation_created_at: str | None = None, turn_index: int | None = None,
) -> None:
    try:
        _append({
            **_identity(attempt), "phase": "message_bound",
            "conversation_key": _key(f"conversation|{conversation_id}") if conversation_id is not None else None,
            "message_key": _key(f"message|{message_id}") if message_id is not None else None,
            "conversation_created_at": conversation_created_at, "turn_index": turn_index,
        })
    except OSError:
        logger.error("topic_decision_audit_write_failed")


def observe_topic_frame(attempt: dict, frame: str) -> None:
    if "_first_visible_ms" in attempt:
        return
    for block in frame.split("\n\n"):
        lines = block.splitlines()
        event = next((line[6:].strip() for line in lines if line.startswith("event:")), "")
        if event not in {"chunk", "done"}:
            continue
        data = "\n".join(line[5:].strip() for line in lines if line.startswith("data:"))
        try:
            content = json.loads(data).get("content")
        except (ValueError, AttributeError):
            continue
        if isinstance(content, str) and content.strip():
            attempt["_first_visible_ms"] = round((perf_counter() - attempt["_started"]) * 1000, 3)
            return


def record_topic_output(attempt: dict, *, issues: list[str], rule_id: str | None) -> None:
    attempt["_output_rewrites"] = attempt.get("_output_rewrites", 0) + 1
    _append({
        **_identity(attempt), "phase": "output_rewrite", "issues": issues, "rule_id": rule_id,
    })


def finish_topic_audit(attempt: dict, outcome: str) -> None:
    _append({
        **_identity(attempt), "phase": "request_end", "outcome": outcome,
        "input_decision_recorded": bool(attempt.get("_decision_recorded")),
        "exit_kind": attempt.get("_exit_kind", "input_pipeline"),
        "output_rewrites": attempt.get("_output_rewrites", 0),
        "first_visible_ms": attempt.get("_first_visible_ms"),
        "request_elapsed_ms": round((perf_counter() - attempt["_started"]) * 1000, 3),
        **({"role_rewritten": True} if attempt.get("role_rewritten") else {}),
        **({"quota_settlement": attempt["_quota_settlement"]} if "_quota_settlement" in attempt else {}),
    })
