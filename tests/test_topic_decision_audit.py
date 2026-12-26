import asyncio
import json
import runpy
from pathlib import Path
from time import perf_counter

import httpx

from backend.services import topic_decision_audit as audit
from backend.services.first_refusal_audit import trace_first_question
from backend.services.intent_classify_service import IntentClassifyService
from backend.services.store_service import MemoryStore
from backend.services.topic_model_service import TopicModelService


def test_audit_directory_isolated_by_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("TOPIC_DECISION_AUDIT_DIR", raising=False)
    assert runpy.run_path(audit.__file__)["AUDIT_DIRECTORY"] == Path("data/topic-decisions")
    directory = tmp_path / "isolated"
    monkeypatch.setenv("TOPIC_DECISION_AUDIT_DIR", str(directory))
    isolated = runpy.run_path(audit.__file__)
    isolated["start_topic_audit"](user_id=1, request_id="synthetic")
    assert (directory / ".correlation-key").is_file()
    assert len(list(directory.glob("*.jsonl"))) == 1


def test_local_accept_and_cached_rejection_keep_distinct_provenance(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "AUDIT_DIRECTORY", tmp_path)
    model = TopicModelService(
        mode="accept_only", url="http://local/classify",
        transport=httpx.MockTransport(lambda request: httpx.Response(
            200, json={"p_academic": 0.99, "model_version": "test-model"},
        )),
    )
    service = IntentClassifyService(topic_model=model, store_backend=MemoryStore())

    async def run():
        with trace_first_question(True) as trace:
            verdict = await service.classify_topic_with_source(question="合力怎么求", subject="物理")
        assert verdict.label == "academic" and not verdict.verified_by_llm
        assert trace["laya_score"] == 0.99
        audit.log_topic_decision(
            subject="物理", question="合力怎么求", allowed=True,
            reason="topic_model_academic", models=trace, started=perf_counter(),
            request_id="private-request", user_id=123, conversation_id=456, has_image=False,
        )
        key = service._topic_cache_key("input", "物理", "合力怎么求")
        service.store_backend.set(key, "off_topic", ttl_seconds=100)
        with trace_first_question(True) as trace:
            verdict = await service.classify_topic_with_source(question="合力怎么求", subject="物理")
        assert verdict.label == "off_topic" and trace["source"] == "cache"
        assert "laya_score" not in trace
        audit.log_topic_decision(
            subject="物理", question="合力怎么求", allowed=False,
            reason="topic_classifier_rejected", models=trace, started=perf_counter(),
            request_id="private-request", user_id=123, conversation_id=456, has_image=False,
        )
        await service.aclose()

    asyncio.run(run())
    records = [json.loads(line) for path in tmp_path.glob("*.jsonl") for line in path.read_text().splitlines()]
    records = [r for r in records if r.get("phase") == "input_decision"]
    assert [r["source"] for r in records] == ["laya", "cache"]
    assert records[0]["event_key"] == records[1]["event_key"]
    assert records[0]["candidate"] and records[1]["candidate"]
    serialized = json.dumps(records, ensure_ascii=False)
    assert "合力怎么求" not in serialized and "private-request" not in serialized
    assert all(len(r["conversation_key"]) == 64 for r in records)
    assert all(path.stat().st_mode & 0o077 == 0 for path in tmp_path.glob("*.jsonl"))


def test_audit_write_failure_does_not_change_classification(tmp_path, monkeypatch, caplog):
    obstacle = tmp_path / "file"
    obstacle.write_text("x")
    monkeypatch.setattr(audit, "AUDIT_DIRECTORY", obstacle)
    audit.log_topic_decision(
        subject="数学", question="私有题目", allowed=True, reason="topic_verified",
        models={"source": "classifier", "classifier_called": True},
        started=perf_counter(), request_id=None, user_id=1,
        conversation_id=None, has_image=False,
    )
    assert "topic_decision_audit_write_failed" in caplog.text
    assert "私有题目" not in caplog.text


def test_unavailable_local_model_still_records_real_remote_review(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "AUDIT_DIRECTORY", tmp_path)

    def unavailable(request):
        raise httpx.ReadTimeout("private upstream text")

    class Classifier:
        async def complete_response(self, *args, **kwargs):
            return "academic"

    model = TopicModelService(
        mode="accept_only", url="http://local/classify",
        transport=httpx.MockTransport(unavailable),
    )
    service = IntentClassifyService(
        topic_model=model, store_backend=MemoryStore(), llm=Classifier(),
    )

    async def run():
        with trace_first_question(True) as trace:
            result = await service.classify_topic_with_source(question="函数", subject="数学")
        assert result.label == "academic" and result.verified_by_llm
        assert trace["laya_status"] == "timeout"
        assert trace["classifier_called"] is True
        assert trace["source"] == "classifier"
        assert trace["input_kind"] == "ordinary"
        await service.aclose()

    asyncio.run(run())


def test_context_is_frozen_and_kept_out_of_operational_records(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "AUDIT_DIRECTORY", tmp_path)
    with audit.capture_topic_context() as context:
        payload = {"text": "不会", "context": "private-name 的上一问", "subject": "物理"}
        audit.record_topic_context(laya_payload=payload)
        payload["context"] = "edited afterwards"
    attempt = audit.start_topic_audit(user_id=123, request_id="retry")
    audit.log_topic_decision(
        subject="物理", question="private-name 不会", allowed=True, reason="topic_model_academic",
        models={"input_kind": "contextual"}, started=perf_counter(), request_id="retry",
        user_id=123, conversation_id=None, has_image=False, attempt=attempt, context=context,
        redactor=lambda value: value.replace("private-name", "[隐去]"), rules={"version": "fixture"},
    )
    audit.bind_topic_message(attempt, conversation_id=456, message_id=789)
    audit.observe_topic_frame(attempt, 'event: meta\ndata: {"conversation_id":456}\n\n')
    assert "_first_visible_ms" not in attempt
    audit.observe_topic_frame(attempt, 'event: done\ndata: {"content":"你先画受力图"}\n\n')
    audit.finish_topic_audit(attempt, "completed")
    records = [json.loads(line) for path in tmp_path.glob("*.jsonl") for line in path.read_text().splitlines()]
    assert {row["attempt_id"] for row in records} == {attempt["attempt_id"]}
    snapshot = json.loads(next((tmp_path / "review").glob("*.jsonl")).read_text())
    assert snapshot["evidence"]["laya_payload"]["context"] == "[隐去] 的上一问"
    assert "private-name" not in json.dumps(records)
    assert "不会" not in json.dumps(records, ensure_ascii=False)
    assert records[-1]["first_visible_ms"] is not None
    assert records[-1]["input_decision_recorded"] is True
    assert records[-2]["conversation_key"] is not None
    assert audit._key("request|123|retry") == attempt["event_key"]
    retry = audit.start_topic_audit(user_id=123, request_id="retry")
    assert retry["event_key"] == attempt["event_key"]
    assert retry["attempt_id"] != attempt["attempt_id"]


def test_academic_cache_retains_model_provenance_and_supports_legacy_values():
    class Classifier:
        calls = 0

        async def complete_response(self, *args, **kwargs):
            self.calls += 1
            return "academic"

    llm = Classifier()
    service = IntentClassifyService(
        topic_model=TopicModelService(mode="off"), store_backend=MemoryStore(), llm=llm,
    )

    async def run():
        with trace_first_question(True) as original:
            assert await service.classify_topic(question="合力", subject="物理") == "academic"
        with trace_first_question(True) as cached:
            assert await service.classify_topic(question="合力", subject="物理") == "academic"
        assert llm.calls == 1 and cached["source"] == "cache"
        assert cached["classifier_prompt_hash"] == original["classifier_prompt_hash"]
        key = service._topic_cache_key("input", "物理", "旧缓存")
        service.store_backend.set(key, "academic", ttl_seconds=100)
        assert await service.classify_topic(question="旧缓存", subject="物理") == "academic"
        await service.aclose()

    asyncio.run(run())
