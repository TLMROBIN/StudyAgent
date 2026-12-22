import asyncio
import json

import httpx
import pytest
from sqlalchemy import select

from backend.models.conversation import Conversation, Message, MessageRole
from backend.models.llm_account import AccountBillingType, LLMProviderAccount
from backend.models.llm_model import LLMModelConfig, LLMQuotaPolicy, QuotaBillingMode
from backend.models.llm_usage import LLMUsageEvent
from backend.models.system_config import SystemConfig
from backend.routers import chat as chat_router
from backend.services import chat_routing_service
from backend.services.chat_routing_service import CHAT_ROUTING_KEY, ChatModelAssignments
from backend.services.intent_classify_service import IntentClassifyService
from backend.services.llm_service import LLMService
from backend.services.metrics_service import chat_topic_provider_tokens_total
from backend.services.rag_service import RetrievalResult
from backend.services.store_service import MemoryStore
from backend.services.topic_model_service import TopicModelService
from test_chat_stream import (
    _build_chat_test_client, _build_session_factory, _create_student, _make_test_image_bytes, _parse_sse,
)
from test_llm_provider_config import _build_provider_test_client, _create_admin

QWEN = "esm-qwen3-7-plus"
QWEN_UPSTREAM = "qwen/qwen3.7-plus/v2"
QWEN_FLASH_UPSTREAM = "qwen/qwen3.8-flash"
MINIMAX = "minimax-m3-1-flash"
MINIMAX_UPSTREAM = "MiniMax-M3.1-Flash"
GLM = "glm-5.3-flash-chat"
VISION = ("vision-a", "vision-b", "vision-c")
TARGET = ChatModelAssignments(
    student_keys=[QWEN, MINIMAX], topic_primary_key=MINIMAX, topic_fallback_keys=[GLM],
    answer_fallback_keys=[GLM], image_keys=list(VISION),
)
ROUTING_PATH = "/api/llm-providers/models/routing"
CHAT_PATH = "/api/chat/stream"


def seed_models(factory):
    names = ("ESM", "minimax", "302ai")
    specs = [
        (QWEN, "千问 3.7 Plus", QWEN_UPSTREAM, "ESM"),
        (MINIMAX, "MiniMax M3.1-Flash", MINIMAX_UPSTREAM, "minimax"),
        (GLM, "GLM-5.3-Flash", "glm-5.3-flash", "302ai"),
        ("other", "其他测试模型", "unsupported-v1", "ESM"),
    ] + [(key, key, key, "302ai") for key in VISION]
    with factory() as db:
        accounts = {
            name: LLMProviderAccount(
                provider_name=name, display_name=name,
                base_url=("https://model-router.edu-aliyun.com/v1" if name == "ESM" else f"https://{name}.example.invalid/v1"),
                api_key="synthetic", account_billing_type=AccountBillingType.PAY_AS_YOU_GO,
            )
            for name in names
        }
        db.add_all(accounts.values())
        db.flush()
        for order, (key, name, model, provider) in enumerate(specs):
            item = LLMModelConfig(
                model_key=key, display_name=name, provider_model=model, provider_account_id=accounts[provider].id,
                capability_text=key not in VISION, capability_vision=key in VISION,
                is_primary=key == QWEN, is_fallback=key == GLM, sort_order=order,
            )
            item.quota_policy = LLMQuotaPolicy(
                billing_mode=QuotaBillingMode.REQUEST_COUNT, user_daily_request_limit=100,
                school_daily_request_limit=1000,
            )
            db.add(item)
        db.commit()


@pytest.fixture
def model_environment(monkeypatch, tmp_path):
    factory = _build_session_factory()
    student, admin = _create_student(factory), _create_admin(factory)
    seed_models(factory)
    service = LLMService()
    service._session_factory = factory
    monkeypatch.setattr(chat_routing_service, "SessionLocal", factory)
    monkeypatch.setattr(chat_router, "llm_service", service)
    monkeypatch.setattr("backend.services.chat_image_understanding_service.llm_service", service)
    monkeypatch.setattr(chat_router.chat_attachment_service, "base_dir", tmp_path)
    monkeypatch.setattr(chat_router.llm_quota_service, "store", MemoryStore())
    monkeypatch.setattr(chat_router.request_replay_service, "store_backend", MemoryStore())
    monkeypatch.setattr(chat_router.question_cache_service, "is_cacheable", lambda **kwargs: False)
    monkeypatch.setattr(chat_router.rag_service, "retrieve", lambda *args, **kwargs: RetrievalResult(context="", chunks=[]))

    async def no_suggestions(**kwargs):
        return []

    monkeypatch.setattr(chat_router.suggested_reply_service, "generate", no_suggestions)
    yield factory, student, admin, service
    asyncio.run(service.aclose())


def test_independent_admin_model_assignments(model_environment):
    factory, student, admin, _ = model_environment
    student_api = _build_provider_test_client(factory, student)
    admin_api = _build_provider_test_client(factory, admin)
    chat_api = _build_chat_test_client(factory, student)
    assert student_api.put(ROUTING_PATH, json=TARGET.model_dump()).status_code == 403
    assert student_api.get(ROUTING_PATH).status_code == 403
    with factory() as db:
        db.add(SystemConfig(key=CHAT_ROUTING_KEY, value='{"student_keys": null, "topic_primary_key": null}'))
        db.commit()
    legacy = admin_api.get(ROUTING_PATH).json()
    assert legacy["topic_keys"] == [MINIMAX]
    assert legacy["image_keys"] == [VISION[0]]
    assert legacy["fallback_keys"] == [] and legacy["assignments"]["topic_fallback_keys"] == []
    assert set(admin_api.get(ROUTING_PATH).json()["student_keys"]) == {QWEN, MINIMAX, GLM, "other"}
    for assignment in (
        {"student_keys": ["missing"]}, {"student_keys": [MINIMAX]}, {"student_keys": [VISION[0]]}, {"student_keys": [MINIMAX, MINIMAX]},
        {"topic_primary_key": VISION[0]}, {"topic_primary_key": "missing"},
        {"image_keys": [VISION[0], VISION[0]]}, {"answer_fallback_keys": [VISION[0]]},
        {"topic_primary_key": GLM, "topic_fallback_keys": [GLM]},
    ):
        assert admin_api.put(ROUTING_PATH, json=assignment).status_code == 422
    routing = admin_api.put(ROUTING_PATH, json=TARGET.model_dump())
    assert routing.status_code == 200
    assert routing.json()["student_keys"] == [QWEN, MINIMAX]
    assert routing.json()["fallback_keys"] == [GLM]
    assert routing.json()["image_keys"] == list(VISION)
    assert routing.json()["topic_keys"] == [MINIMAX, GLM]
    assert routing.json()["topic_routes"] == [
        {"role": "primary", "model_key": MINIMAX, "source": "admin", "configured": True},
        {"role": "fallback", "model_key": GLM, "source": "admin", "configured": True},
    ]
    assert routing.json()["delete_blockers"][MINIMAX] == ["topic_primary"]
    assert routing.json()["delete_blockers"][GLM] == []
    assert [row["key"] for row in chat_api.get("/api/chat/models").json()] == [QWEN, MINIMAX]
    assert [row["key"] for row in chat_api.get("/api/chat/models/status").json()] == [QWEN, MINIMAX]

    models = {row["model_key"]: row for row in admin_api.get("/api/llm-providers/models").json()}
    assert set(models) == {QWEN, MINIMAX, GLM, "other", *VISION}
    for key in (QWEN, MINIMAX):
        assert admin_api.delete(f"/api/llm-providers/models/{models[key]['id']}").status_code == 409
    mini = models[MINIMAX]
    assert admin_api.put(f"/api/llm-providers/models/{mini['id']}", json={**mini, "is_enabled": False}).status_code == 409
    account_path = f"/api/llm-providers/accounts/{mini['provider_account_id']}"
    account = next(row for row in admin_api.get("/api/llm-providers/accounts").json() if row["id"] == mini["provider_account_id"])
    assert admin_api.put(account_path, json={**account, "is_enabled": False}).status_code == 409

    # A model may run classification while staying absent from the student menu.
    changed = admin_api.put(ROUTING_PATH, json={"topic_primary_key": "other"}).json()
    assert changed["topic_keys"] == ["other", GLM]
    assert changed["default_key"] == QWEN
    assert changed["student_keys"] == [QWEN, MINIMAX]
    other = models["other"]
    assert admin_api.put(f"/api/llm-providers/models/{other['id']}", json={**other, "is_primary": True}).status_code == 409
    assert admin_api.get(ROUTING_PATH).json()["default_key"] == QWEN

    # Removal cleans all lists in the same transaction, including the last backup.
    assert admin_api.put(ROUTING_PATH, json={"student_keys": [QWEN, MINIMAX, GLM]}).status_code == 200
    assert admin_api.delete(f"/api/llm-providers/models/{models[GLM]['id']}").status_code == 204
    after = admin_api.get(ROUTING_PATH).json()
    assert after["student_keys"] == [QWEN, MINIMAX]
    assert after["fallback_keys"] == []
    assert after["topic_keys"] == ["other"]
    assert admin_api.put(ROUTING_PATH, json={"topic_primary_key": None}).json()["topic_keys"] == []

    with factory() as db:
        past = Conversation(student_id=student.id, subject="物理")
        db.add(past)
        db.flush()
        past_id = past.id
        db.add(Message(
            conversation_id=past_id, role=MessageRole.ASSISTANT, turn_index=1,
            content="先想想物块受到哪些力？", llm_model_key=MINIMAX,
        ))
        db.commit()
    assert admin_api.delete(f"/api/llm-providers/models/{mini['id']}").status_code == 204
    assert [row["key"] for row in chat_api.get("/api/chat/models").json()] == [QWEN]
    assert chat_api.get(f"/api/chat/history/{past_id}").json()["messages"][0]["llm_model_key"] == MINIMAX
    with factory() as db:
        assert db.get(LLMModelConfig, mini["id"]).archived_at is not None
    restored = admin_api.post("/api/llm-providers/models", json={**mini, "display_name": "恢复的答疑模型"})
    assert restored.status_code == 201 and restored.json()["id"] == mini["id"]
    assert chat_api.get(f"/api/chat/history/{past_id}").json()["messages"][0]["llm_model_key"] == MINIMAX




def test_two_daily_quotas_deep_reasoning_and_hidden_history_retry(model_environment, monkeypatch):
    factory, student, admin, service = model_environment
    admin_api = _build_provider_test_client(factory, admin)
    student_api = _build_chat_test_client(factory, student)
    requests = []
    reject_glm = True

    async def academic(**kwargs):
        return "academic"

    monkeypatch.setattr(chat_router.intent_classify_service, "classify_topic", academic)

    def upstream(request):
        payload = json.loads(request.content)
        requests.append(payload)
        model = payload["model"]
        if model == VISION[1]:
            return httpx.Response(200, json={"choices": [{"message": {"content": "synthetic invalid structured result"}}]})
        if model == VISION[0]:
            assert not payload["stream"]
            assert "enable_thinking" not in payload and "reasoning_effort" not in payload
            image_result = {
                "is_academic": True, "subject_guess": "物理",
                "question_text": "图中物块受拉力与摩擦力，如何确定合力方向？",
                "known_conditions": ["物块受拉力与摩擦力"], "printed_answer": "印刷参考答案 D",
            }
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(image_result)}}]})
        assert payload["stream"]
        if model == "glm-5.3-flash" and reject_glm:
            return httpx.Response(429)
        frames = [
            {"choices": [{"delta": {"reasoning_content": "private-chain-sentinel"}}]},
            {"choices": [{"delta": {"content": "你能先说说研究对象受到了哪些力吗？"}}]},
            {"choices": [], "usage": {"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100}},
        ]
        return httpx.Response(200, text="".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n")

    service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    service._vision_http_client = service._chat_http_client
    base = {"subject": "物理", "message": "牛顿第二定律如何分析受力？"}
    old_payload = {**base, "request_id": "old-glm", "llm_model": GLM, "explicit_model": True}
    failed = dict(_parse_sse(student_api.post(CHAT_PATH, json=old_payload).text))
    assert failed["error"]["retry_allowed"]
    # Simulate the legacy schema contents: the failed user message did not store the model.
    with factory() as db:
        message = db.get(Message, failed["meta"]["user_message_id"])
        message.llm_model_key = None
        db.commit()
    assert admin_api.put(ROUTING_PATH, json=TARGET.model_dump()).status_code == 200

    def remaining():
        return {row["key"]: (row["quota"]["daily_request_limit"], row["quota"]["remaining_requests"])
                for row in student_api.get("/api/chat/models").json()}

    assert remaining() == {QWEN: (100, 100), MINIMAX: (100, 100)}
    assert student_api.post(CHAT_PATH, json={**old_payload, "request_id": "new-hidden"}).status_code == 422
    assert student_api.post(CHAT_PATH, json={**old_payload, "request_id": "legacy-hidden", "explicit_model": False}).status_code == 422
    wrong_model = {**old_payload, "request_id": "new-unsupported", "llm_model": "other", "deep_reasoning": True}
    assert "不支持手动深度推理" in student_api.post(CHAT_PATH, json=wrong_model).json()["detail"]

    reject_glm = False
    retry = {**old_payload, "request_id": "old-glm-child", "retry_of": "old-glm",
             "conversation_id": failed["meta"]["conversation_id"]}
    forged = {**retry, "request_id": "wrong-hidden-child", "llm_model": "other"}
    assert student_api.post(CHAT_PATH + "/retry", json=forged).status_code == 422
    assert "done" in dict(_parse_sse(student_api.post(CHAT_PATH + "/retry", json=retry).text))
    n = len(requests)
    assert "done" in dict(_parse_sse(student_api.post(CHAT_PATH + "/retry", json=retry).text))
    assert len(requests) == n
    assert remaining() == {QWEN: (100, 100), MINIMAX: (100, 100)}

    for options, expected in (
        ({}, (QWEN_UPSTREAM, "enable_thinking", False)),
        ({"deep_reasoning": True}, (QWEN_UPSTREAM, "enable_thinking", True)),
        ({"llm_model": MINIMAX, "explicit_model": True}, (MINIMAX_UPSTREAM, "reasoning_effort", "low")),
        ({"llm_model": MINIMAX, "explicit_model": True, "deep_reasoning": True}, (MINIMAX_UPSTREAM, "reasoning_effort", "high")),
    ):
        model, field, value = expected
        result = student_api.post(CHAT_PATH, json={**base, **options})
        assert result.status_code == 200 and "done" in dict(_parse_sse(result.text)), result.text
        assert (requests[-1]["model"], requests[-1][field]) == (model, value)
        assert "private-chain-sentinel" not in result.text
    assert remaining() == {QWEN: (100, 98), MINIMAX: (100, 98)}

    assert admin_api.put(ROUTING_PATH, json={"image_keys": [VISION[1], VISION[0]]}).status_code == 200
    image = student_api.post(CHAT_PATH, data={**base, "deep_reasoning": "true"},
                             files={"image": ("synthetic.png", _make_test_image_bytes(), "image/png")})
    assert image.status_code == 200 and "done" in dict(_parse_sse(image.text)), image.text
    assert [body["model"] for body in requests[-3:]] == [VISION[1], VISION[0], QWEN_UPSTREAM]
    assert "印刷参考答案 D" not in image.text and "private-chain-sentinel" not in image.text
    with factory() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == QWEN))
        for index in range(97):
            request_id = f"synthetic-{index}"
            result = chat_router.llm_quota_service.check_and_reserve(
                db=db, user=student, model_config=model, request_id=request_id, prompt_messages=[],
            )
            assert result.allowed
        assert len(db.scalars(select(LLMUsageEvent)).all()) == 6
    assert remaining() == {QWEN: (100, 0), MINIMAX: (100, 98)}
    exhausted = student_api.post(CHAT_PATH, json=base)
    assert exhausted.status_code == 429
    assert exhausted.json()["detail"]["model_key"] == QWEN
    assert remaining()[MINIMAX] == (100, 98)


def test_laya_and_independent_metered_classifier_routes(model_environment, monkeypatch):
    factory, student, admin, service = model_environment
    admin_api = _build_provider_test_client(factory, admin)
    assert admin_api.put(ROUTING_PATH, json=TARGET.model_dump()).status_code == 200
    local_mode = "accept"
    remote_calls = []

    def local(request):
        if local_mode == "outage":
            raise httpx.ConnectError("synthetic Laya unavailable", request=request)
        return httpx.Response(200, json={"p_academic": 0.99 if local_mode == "accept" else 0.5})

    def remote(request):
        payload = json.loads(request.content)
        remote_calls.append(payload["model"])
        if payload["model"] == MINIMAX_UPSTREAM and local_mode == "outage":
            return httpx.Response(429)
        label = "off_topic" if "电视剧" in payload["messages"][-1]["content"] else "academic"
        return httpx.Response(200, json={
            "choices": [{"message": {"content": label}}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 2, "total_tokens": 32},
        })

    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(remote))
    service._chat_http_client = llm_client
    def laya():
        return TopicModelService(mode="accept_only", url="https://laya.example.invalid/classify",
                                 transport=httpx.MockTransport(local))

    classifier = IntentClassifyService(llm=service, store_backend=MemoryStore(), topic_model=laya(), contextual_model=laya())
    monkeypatch.setattr(chat_router, "intent_classify_service", classifier)
    with factory() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == MINIMAX))
        model.quota_policy.provider_weekly_request_limit = 2
        db.commit()

    def classify(question, **kwargs):
        return asyncio.run(classifier.classify_topic_with_source(
            question=question, subject="物理", model_key=QWEN, **kwargs,
        ))

    assert classify("牛顿第二定律如何分析受力？").label == "academic"
    assert classify("它向右", context="小球受力", followup_prompt="方向是哪边？",
                    contextual_model_eligible=True).label == "academic"
    assert remote_calls == []

    local_mode = "uncertain"
    token_counter = chat_topic_provider_tokens_total.labels(provider="minimax", model_key=MINIMAX, kind="prompt")
    before = token_counter._value.get()
    assert classify("斜面上的摩擦力怎么分析？").verified_by_llm
    assert remote_calls == [MINIMAX_UPSTREAM]
    assert token_counter._value.get() - before == 30

    local_mode = "outage"
    assert classify("往右", context="斜面受力", followup_prompt="摩擦力方向是什么？",
                    contextual_model_eligible=True).verified_by_llm
    assert remote_calls == [MINIMAX_UPSTREAM, MINIMAX_UPSTREAM, "glm-5.3-flash"]
    assert classify("请推荐电视剧", context="斜面受力", followup_prompt="摩擦力方向是什么？").label == "off_topic"
    assert remote_calls == [MINIMAX_UPSTREAM, MINIMAX_UPSTREAM, "glm-5.3-flash", "glm-5.3-flash"]
    client = _build_chat_test_client(factory, student)
    explicit_off_topic = client.post(CHAT_PATH, json={"subject": "物理", "message": "今天天气怎么样"})
    assert chat_router.filter_service.refusal_text in explicit_off_topic.text
    assert len(remote_calls) == 4

    # Existing answer preflight sees shared provider caps, while personal and school counters remain untouched.
    with factory() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == MINIMAX))
        quota = chat_router.llm_quota_service
        assert quota.preflight(user=student, model_config=model, prompt_text="").reason == "provider_weekly_limit"
        assert quota.quota_snapshot_for_user(db=db, user=student, model_config=model).remaining_requests == 100
        assert quota.store.quota_snapshot([quota._reservation_keys_and_amount(student, model, model.quota_policy, [])[0][1]])[0].remaining == 1000
        for table in (Conversation, Message, LLMUsageEvent):
            assert db.scalars(select(table)).all() == []
    asyncio.run(classifier.aclose())


def test_esm_flash_classification_uses_short_visible_output_without_answer_quota(model_environment):
    factory, student, admin, service = model_environment
    with factory() as db:
        db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == QWEN)).provider_model = QWEN_FLASH_UPSTREAM
        db.commit()
    admin_api = _build_provider_test_client(factory, admin)
    assert admin_api.put(ROUTING_PATH, json={"topic_primary_key": QWEN}).status_code == 200
    deliveries = iter((
        (200, {"choices": [{"message": {"content": "academic"}}]}),
        (200, {"choices": [{"message": {"content": "off_topic"}}]}),
        (200, {"choices": [{"message": {"content": "", "reasoning_content": "private reasoning"}}]}),
        (503, {"error": {"message": "synthetic outage"}}),
    ))
    sent = []

    def upstream(request):
        body = json.loads(request.content)
        sent.append(body)
        status, response = next(deliveries)
        return httpx.Response(status, json=response)

    service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    classifier = IntentClassifyService(llm=service, store_backend=MemoryStore())

    async def classify():
        try:
            for question, expected in (
                ("斜面上的合外力如何确定？", "academic"),
                ("推荐一部电视剧。", "off_topic"),
                ("动量定理的适用范围是什么？", None),
                ("向心加速度如何判断方向？", None),
            ):
                assert await classifier._classify_topic_llm(
                    question=question, subject="物理", normalized=question, model_key=None,
                    timeout_seconds=None, kind="input", context=None, followup_prompt=None,
                ) == expected
        finally:
            await classifier.aclose()

    asyncio.run(classify())
    assert len(sent) == 4
    for body in sent:
        assert body["model"] == QWEN_FLASH_UPSTREAM
        assert body["stream"] is False
        assert body["enable_thinking"] is False
        assert body["max_completion_tokens"] == 8
        assert "只输出 academic 或 off_topic" in body["messages"][0]["content"]
    with factory() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == QWEN))
        quota = chat_router.llm_quota_service.quota_snapshot_for_user(db=db, user=student, model_config=model)
        assert quota.remaining_requests == 100
        assert db.scalars(select(LLMUsageEvent)).all() == []


@pytest.mark.parametrize("model_key,image_keys", [(QWEN, []), (MINIMAX, [QWEN])])
def test_esm_flash_image_extraction_disables_thinking(model_environment, model_key, image_keys):
    factory, _, admin, service = model_environment
    with factory() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == QWEN))
        model.provider_model = QWEN_FLASH_UPSTREAM
        model.capability_vision = True
        model.vision_understanding_priority = True
        db.commit()
    admin_api = _build_provider_test_client(factory, admin)
    assert admin_api.put(ROUTING_PATH, json={"image_keys": image_keys}).status_code == 200
    sent = []

    def upstream(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "质量 7.3 kg，合力 18.6 N"}}]})

    service._vision_http_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    result = asyncio.run(service.extract_image_text(
        image_bytes=_make_test_image_bytes(), mime_type="image/png", subject="物理", model_key=model_key,
    ))
    assert result == "质量 7.3 kg，合力 18.6 N"
    assert len(sent) == 1
    assert sent[0]["model"] == QWEN_FLASH_UPSTREAM
    assert sent[0]["stream"] is False
    assert sent[0]["enable_thinking"] is False
    assert sent[0]["messages"][0]["content"][1]["type"] == "image_url"
