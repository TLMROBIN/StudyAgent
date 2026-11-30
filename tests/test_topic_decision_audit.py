import asyncio
import json
from time import perf_counter

import httpx

from backend.services import topic_decision_audit as audit
from backend.services.first_refusal_audit import trace_first_question
from backend.services.intent_classify_service import IntentClassifyService
from backend.services.store_service import MemoryStore
from backend.services.topic_model_service import TopicModelService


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
