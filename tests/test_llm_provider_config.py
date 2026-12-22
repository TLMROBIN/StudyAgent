from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.dependencies import get_current_user
from backend.models import agent_config, audit_log, conversation, knowledge, user  # noqa: F401
from backend.models.llm_account import AccountBillingType, LLMProviderAccount
from backend.models.llm_model import LLMModelConfig, LLMQuotaPolicy, QuotaBillingMode
from backend.models.llm_provider import LLMProviderConfig
from backend.models.llm_usage import LLMUsageEvent
from backend.models.user import User, UserRole
from backend.routers import llm_provider
from backend.services import llm_service as llm_service_module
from backend.services.llm_service import LLMCallError, LLMService, ProviderState
from backend.services.store_service import MemoryStore


def _build_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    return TestingSessionLocal


def _create_admin(session_factory) -> User:
    session = session_factory()
    try:
        admin = User(
            username="admin",
            full_name="管理员",
            role=UserRole.ADMIN,
            password_hash="fake-hash",
            must_change_password=False,
            is_active=True,
        )
        session.add(admin)
        session.commit()
        session.refresh(admin)
        session.expunge(admin)
        return admin
    finally:
        session.close()


def _build_provider_test_client(session_factory, current_user: User) -> TestClient:
    app = FastAPI()
    app.include_router(llm_provider.router)

    def override_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    def override_current_user():
        return current_user

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_current_user
    return TestClient(app)


def test_admin_can_create_and_select_llm_providers_without_revealing_api_keys():
    session_factory = _build_session_factory()
    client = _build_provider_test_client(session_factory, _create_admin(session_factory))

    primary_response = client.post(
        "/api/llm-providers/",
        json={
            "name": "MiniMax",
            "base_url": "https://api.minimax.chat/v1",
            "api_key": "primary-secret",
            "model": "MiniMax-M2.7-highspeed",
        },
    )
    fallback_response = client.post(
        "/api/llm-providers/",
        json={
            "name": "Qwen",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "api_key": "fallback-secret",
            "model": "qwen-plus",
        },
    )

    assert primary_response.status_code == 201
    assert fallback_response.status_code == 201

    primary_id = primary_response.json()["id"]
    fallback_id = fallback_response.json()["id"]
    select_response = client.post(
        "/api/llm-providers/selection",
        json={"active_provider_id": primary_id, "fallback_provider_id": fallback_id},
    )

    assert select_response.status_code == 200
    providers = client.get("/api/llm-providers/").json()
    assert [(item["name"], item["is_active"], item["is_fallback"]) for item in providers] == [
        ("MiniMax", True, False),
        ("Qwen", False, True),
    ]
    assert all("api_key" not in item for item in providers)
    assert all(item["has_api_key"] for item in providers)


def test_llm_quota_models_create_relationships_in_sqlite():
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        admin = _create_admin(session_factory)
        account = LLMProviderAccount(
            provider_name="minimax",
            display_name="MiniMax Token Plan",
            base_url="https://api.minimax.chat/v1",
            api_key="secret",
            account_billing_type=AccountBillingType.TOKEN_PLAN,
            created_by=admin.id,
        )
        session.add(account)
        session.flush()
        model = LLMModelConfig(
            model_key="minimax-m27",
            display_name="MiniMax M2.7",
            description="高速答疑模型",
            provider_account_id=account.id,
            provider_model="MiniMax-M2.7-highspeed",
            is_primary=True,
            created_by=admin.id,
        )
        session.add(model)
        session.flush()
        policy = LLMQuotaPolicy(
            model_config_id=model.id,
            billing_mode=QuotaBillingMode.REQUEST_COUNT,
            user_daily_request_limit=20,
            provider_rolling_5h_request_limit=500,
        )
        session.add(policy)
        session.flush()
        usage = LLMUsageEvent(
            user_id=admin.id,
            request_id="request-1",
            model_config_id=model.id,
            provider_account_id=account.id,
            model_key=model.model_key,
            provider_name=account.provider_name,
            provider_model=model.provider_model,
            billing_mode=policy.billing_mode.value,
            request_count=1,
            source="request_count",
            reservation_key="quota:reservation:request-1",
        )
        session.add(usage)
        session.commit()

        stored_model = session.get(LLMModelConfig, model.id)
        assert stored_model is not None
        assert stored_model.provider_account.display_name == "MiniMax Token Plan"
        assert stored_model.quota_policy.billing_mode == QuotaBillingMode.REQUEST_COUNT
        assert stored_model.usage_events[0].request_id == "request-1"
    finally:
        session.close()


def test_admin_can_create_provider_account_and_request_count_model():
    session_factory = _build_session_factory()
    client = _build_provider_test_client(session_factory, _create_admin(session_factory))

    account_response = client.post(
        "/api/llm-providers/accounts",
        json={
            "provider_name": "minimax",
            "display_name": "MiniMax Token Plan",
            "base_url": "https://api.minimax.chat/v1",
            "api_key": "secret",
            "account_billing_type": "token_plan",
            "is_enabled": True,
        },
    )

    assert account_response.status_code == 201
    assert account_response.json()["has_api_key"] is True
    assert "api_key" not in account_response.json()

    model_response = client.post(
        "/api/llm-providers/models",
        json={
            "model_key": "minimax-m27",
            "display_name": "MiniMax M2.7",
            "description": "高速答疑模型",
            "provider_account_id": account_response.json()["id"],
            "provider_model": "MiniMax-M2.7-highspeed",
            "capability_text": True,
            "capability_vision": True,
            "vision_understanding_priority": True,
            "is_enabled": True,
            "is_primary": True,
            "is_fallback": False,
            "sort_order": 10,
            "quota_policy": {
                "billing_mode": "request_count",
                "user_daily_request_limit": 20,
                "provider_rolling_5h_request_limit": 500,
                "count_cache_hit": False,
            },
        },
    )

    assert model_response.status_code == 201
    body = model_response.json()
    assert body["model_key"] == "minimax-m27"
    assert body["capability_vision"] is True
    assert body["vision_understanding_priority"] is True
    assert body["quota_policy"]["billing_mode"] == "request_count"
    assert body["quota_policy"]["user_daily_request_limit"] == 20


def _create_esm_account(client):
    response = client.post(
        "/api/llm-providers/accounts",
        json={
            "provider_name": "ESM",
            "display_name": "ESM",
            "base_url": "https://model-router.edu-aliyun.com/v1",
            "api_key": "synthetic-only",
            "account_billing_type": "pay_as_you_go",
        },
    )
    assert response.status_code == 201
    assert response.json()["provider_name"] == "ESM"
    return response.json()["id"]


def _esm_model_payload(account_id):
    return {
        "model_key": "qwen4-max",
        "display_name": "Qwen4-Max",
        "provider_account_id": account_id,
        "provider_model": "qwen/qwen4-max/v1",
        "quota_policy": {"billing_mode": "request_count", "user_daily_request_limit": 100},
    }


def test_esm_model_uses_separate_internal_and_upstream_ids(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'esm.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    client = _build_provider_test_client(factory, _create_admin(factory))
    account_id = _create_esm_account(client)
    payload = _esm_model_payload(account_id)
    path = "/api/llm-providers/models"
    rejected = client.post(path, json={**payload, "model_key": payload["provider_model"]})
    assert rejected.status_code == 422
    assert rejected.json()["detail"][0]["loc"] == ["body", "model_key"]
    assert client.get(path).json() == []

    role_flags = {"is_primary": True, "is_fallback": True}
    old = client.post(path, json={**payload, "model_key": "old-model", **role_flags})
    assert old.status_code == 201
    created = client.post(path, json={**payload, **role_flags})
    assert created.status_code == 201
    assert client.post(path, json=payload).status_code == 409
    with factory() as db:
        rows = {model.model_key: model for model in db.scalars(select(LLMModelConfig))}
        assert rows["qwen4-max"].provider_model == "qwen/qwen4-max/v1"
        assert rows["qwen4-max"].provider_account_id == account_id
        assert rows["qwen4-max"].quota_policy.user_daily_request_limit == 100
        assert rows["qwen4-max"].is_primary and rows["qwen4-max"].is_fallback
        assert not rows["old-model"].is_primary and not rows["old-model"].is_fallback

    blocked = client.delete(f"/api/llm-providers/accounts/{account_id}")
    assert blocked.status_code == 409
    assert "模型配置" in blocked.json()["detail"]
    restored = client.put(f"{path}/{old.json()['id']}", json={**payload, "model_key": "old-model", **role_flags})
    assert restored.status_code == 200
    active = {row["model_key"]: row for row in client.get(path).json()}
    assert active["old-model"]["is_primary"] and not active["qwen4-max"]["is_primary"]
    assert active["old-model"]["is_fallback"] and not active["qwen4-max"]["is_fallback"]
    engine.dispose()


def test_esm_model_routes_text_stream_and_image_to_exact_upstream_code():
    factory = _build_session_factory()
    client = _build_provider_test_client(factory, _create_admin(factory))
    payload = _esm_model_payload(_create_esm_account(client))
    assert client.post("/api/llm-providers/models", json={
        **payload, "capability_vision": True, "vision_understanding_priority": True,
    }).status_code == 201
    service = LLMService()
    service._session_factory = factory
    requests = []

    def upstream(request):
        body = json.loads(request.content)
        requests.append((str(request.url), body))
        if body["stream"]:
            events = (
                'data: {"choices":[{"delta":{"content":"先看图中力的方向。"},"finish_reason":null}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":6,"total_tokens":10}}\n\n'
                'data: [DONE]\n\n'
            )
            return httpx.Response(200, text=events, headers={"Content-Type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "图中标记 F₁"}}]})

    async def verify():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as mock:
            service._chat_http_client = service._vision_http_client = mock
            events = [event async for event in service.stream_events(
                [{"role": "user", "content": "力的方向怎么判断？"}], "", model_key="qwen4-max",
            )]
            assert [event.type for event in events] == ["chunk", "usage"]
            assert events[0].content == "先看图中力的方向。"
            assert events[1].usage.total_tokens == 10
            assert service.prefers_vision_understanding("qwen4-max")
            assert await service.extract_image_text(
                image_bytes=b"synthetic-image", mime_type="image/png", subject="物理", model_key="qwen4-max",
            ) == "图中标记 F₁"

    asyncio.run(verify())
    assert [url for url, _ in requests] == ["https://model-router.edu-aliyun.com/v1/chat/completions"] * 2
    assert [body["model"] for _, body in requests] == ["qwen/qwen4-max/v1"] * 2
    assert requests[0][1]["stream_options"] == {"include_usage": True}
    assert requests[1][1]["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_model_routing_reports_actual_menu_backup_and_image_order():
    factory = _build_session_factory()
    client = _build_provider_test_client(factory, _create_admin(factory))
    account_id = _create_esm_account(client)
    disabled_id = _create_esm_account(client)
    with factory() as db:
        db.get(LLMProviderAccount, disabled_id).is_enabled = False
        db.commit()
    path = "/api/llm-providers/models"
    assert client.get(f"{path}/routing").json()["builtin_default"] is True
    for key, fields in (
        ("default-text", {"is_primary": True, "sort_order": 5}),
        ("backup-image", {"is_fallback": True, "capability_vision": True, "sort_order": 2}),
        ("image-only", {"provider_model": "qwen/vision/v1", "capability_text": False, "capability_vision": True, "sort_order": 1}),
        ("image-duplicate", {"capability_text": False, "capability_vision": True, "sort_order": 3}),
        ("disabled-account", {"provider_account_id": disabled_id, "capability_vision": True, "vision_understanding_priority": True}),
        ("disabled-model", {"is_enabled": False, "capability_vision": True}),
    ):
        assert client.post(path, json={**_esm_model_payload(account_id), "model_key": key, **fields}).status_code == 201
    initial = client.get(f"{path}/routing").json()
    assert initial["fallback_keys"] == []
    assert initial["image_keys"] == initial["assignments"]["image_keys"] == ["image-only"]
    summary = client.put(f"{path}/routing", json={
        "answer_fallback_keys": ["backup-image"],
        "image_keys": ["image-only", "image-duplicate", "backup-image"],
    }).json()
    assert summary["default_key"] == "default-text"
    assert summary["student_keys"] == ["default-text", "backup-image", "disabled-account"]
    assert summary["direct_text_keys"] == ["default-text", "backup-image"]
    assert summary["fallback_keys"] == ["backup-image"]
    assert summary["default_text_chain"] == ["default-text", "backup-image"]
    assert summary["manual_text_fallback_keys"]["default-text"] == []
    assert summary["image_keys"] == ["image-only", "image-duplicate", "backup-image"]
    assert summary["image_first_keys"] == ["disabled-account"]
    assert summary["image_preferred_keys"] == []
    assert summary["delete_blockers"]["default-text"] == ["default_answer"]
    assert summary["delete_blockers"]["image-only"] == []
    assert summary["delete_blockers"]["disabled-model"] == []
    image = next(row for row in client.get(path).json() if row["model_key"] == "image-only")
    image_path = f"{path}/{image['id']}"
    assert client.delete(image_path).status_code == 204
    with factory() as db:
        assert db.get(LLMModelConfig, image["id"]) is None
    assert client.get(f"{path}/routing").json()["image_keys"] == ["image-duplicate", "backup-image"]
    alternate_account_id = _create_esm_account(client)
    backup = next(row for row in client.get(path).json() if row["model_key"] == "backup-image")
    assert client.put(f"{path}/{backup['id']}", json={
        **backup, "provider_account_id": alternate_account_id,
    }).status_code == 200
    assert client.get(f"{path}/routing").json()["manual_text_fallback_keys"]["default-text"] == ["backup-image"]
    clearing = client.put(f"{path}/routing", json={"image_keys": []})
    assert clearing.status_code == 200 and clearing.json()["assignments"]["image_keys"] == []
    assert client.get(f"{path}/routing").json()["image_keys"] == []



@pytest.mark.parametrize(("primary", "admin_override", "expected"), [
    ("", False, []),
    ("classification-backup", False, [("primary", "classification-backup", "settings", True)]),
    ("missing-primary", False, [
        ("primary", "missing-primary", "settings", False),
    ]),
    ("configured-primary", True, [
        ("primary", "configured-primary", "admin", True),
        ("fallback", "classification-backup", "admin", True),
    ]),
])
def test_model_routing_reports_configured_topic_attempt_order(monkeypatch, primary, admin_override, expected):
    settings = llm_provider.llm_service.settings
    monkeypatch.setattr(settings, "topic_classifier_primary_model_key", primary if not admin_override else "")
    monkeypatch.setenv("TOPIC_CLASSIFIER_FALLBACK_MODEL_KEY", "classification-backup")
    factory = _build_session_factory()
    client = _build_provider_test_client(factory, _create_admin(factory))
    account_id = _create_esm_account(client)
    path = "/api/llm-providers/models"
    for key in ("configured-primary", "classification-backup"):
        assert client.post(path, json={**_esm_model_payload(account_id), "model_key": key}).status_code == 201
    if admin_override:
        assert client.put(f"{path}/routing", json={"topic_primary_key": primary, "topic_fallback_keys": ["classification-backup"]}).status_code == 200
    response = client.get(f"{path}/routing")
    assert response.status_code == 200
    summary = response.json()
    assert summary["topic_keys"] == [key for _, key, _, _ in expected]
    assert summary["topic_routes"] == [
        {"role": role, "model_key": key, "source": source, "configured": configured}
        for role, key, source, configured in expected
    ]


@pytest.mark.parametrize(("scenario", "expected", "upstream_model"), [
    ("ok", "已验证", "qwen/qwen4-max/v1"),
    ("ok", "已验证", "qwen/qwen3.8-flash"),
    (401, "认证失败", "qwen/qwen4-max/v1"),
    (429, "限流", "qwen/qwen4-max/v1"),
    ("timeout", "超时", "qwen/qwen4-max/v1"),
    ("no-image", "未识别", "qwen/qwen4-max/v1"),
])
def test_admin_model_probe_is_bounded_and_never_uses_backup(monkeypatch, scenario, expected, upstream_model):
    factory = _build_session_factory()
    admin = _create_admin(factory)
    client = _build_provider_test_client(factory, admin)
    account_id = _create_esm_account(client)
    path = "/api/llm-providers/models"
    assert client.post(path, json={
        **_esm_model_payload(account_id), "model_key": "backup", "provider_model": "backup-only", "is_fallback": True,
    }).status_code == 201
    model = client.post(path, json={
        **_esm_model_payload(account_id), "provider_model": upstream_model, "capability_vision": True, "is_enabled": False,
    })
    assert model.status_code == 201
    model_id = model.json()["id"]
    sent = []

    def upstream(request):
        body = json.loads(request.content)
        sent.append(body)
        assert str(request.url) == "https://model-router.edu-aliyun.com/v1/chat/completions"
        assert body["model"] == upstream_model
        assert request.headers["Authorization"] == "Bearer synthetic-only"
        if scenario == "timeout":
            raise httpx.ReadTimeout("mock timeout")
        if isinstance(scenario, int):
            return httpx.Response(scenario, json={"error": {"message": "provider-echo-must-not-leak"}})
        if body["stream"]:
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n')
        assert body["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
        if body["max_completion_tokens"] < 256:
            return httpx.Response(200, json={"choices": [{
                "finish_reason": "length", "message": {"content": "", "reasoning_content": "probe reasoning"},
            }]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "blue" if scenario == "ok" else "red"}}]})

    async def http_client():
        return httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    service = llm_provider.llm_service
    # Mock only the transport-facing clients so both real request paths are exercised.
    with factory() as db:
        snapshot_before = db.scalars(select(LLMUsageEvent)).all()
    monkeypatch.setattr(llm_provider, "store", MemoryStore())
    with TestClient(client.app) as active:
        http = active.portal.call(http_client)
        async def mock_client():
            return http
        monkeypatch.setattr(service, "_get_chat_http_client", mock_client)
        monkeypatch.setattr(service, "_get_vision_http_client", mock_client)
        probe_path = f"{path}/{model_id}/probe"
        denied = _build_provider_test_client(factory, User(id=99, role=UserRole.TEACHER))
        assert denied.post(probe_path).status_code == 403
        response = active.post(probe_path)
        assert response.status_code == 200
        result = response.json()
        if scenario == "ok":
            assert result["text"]["status"] == result["vision"]["status"] == "passed"
        elif scenario == "no-image":
            assert result["text"]["status"] == "passed" and expected in result["vision"]["detail"]
        else:
            assert result["text"]["status"] == result["vision"]["status"] == "failed"
            assert expected in result["text"]["detail"] and expected in result["vision"]["detail"]
        assert "synthetic-only" not in response.text and "provider-echo-must-not-leak" not in response.text
        assert active.post(probe_path).status_code == 429
        active.portal.call(http.aclose)
    assert len(sent) == 2
    if upstream_model == "qwen/qwen3.8-flash":
        assert [body["enable_thinking"] for body in sent] == [False, False]
    else:
        assert all("enable_thinking" not in body for body in sent)
    with factory() as db:
        assert db.scalars(select(LLMUsageEvent)).all() == snapshot_before == []


def test_provider_account_delete_protects_history_and_checks_admin():
    factory = _build_session_factory()
    admin = _create_admin(factory)
    client = _build_provider_test_client(factory, admin)
    old_id = _create_esm_account(client)
    target_id = _create_esm_account(client)
    unused_id = _create_esm_account(client)
    assert client.post("/api/llm-providers/models", json=_esm_model_payload(old_id)).status_code == 201
    with factory() as db:
        model = db.scalar(select(LLMModelConfig))
        db.add(LLMUsageEvent(
            user_id=admin.id, model_config_id=model.id, provider_account_id=old_id,
            model_key=model.model_key, provider_name="ESM", provider_model=model.provider_model,
            billing_mode="request_count",
        ))
        model_id = model.id
        db.commit()
    assert client.put(f"/api/llm-providers/models/{model_id}", json=_esm_model_payload(target_id)).status_code == 200
    path = "/api/llm-providers/accounts"
    blocked = client.delete(f"{path}/{old_id}")
    assert blocked.status_code == 409 and "历史用量" in blocked.json()["detail"]
    non_admin = User(id=99, role=UserRole.TEACHER)
    assert _build_provider_test_client(factory, non_admin).delete(f"{path}/{unused_id}").status_code == 403
    assert client.delete(f"{path}/{unused_id}").status_code == 204
    assert client.delete(f"{path}/{unused_id}").status_code == 404
    assert {row["id"] for row in client.get(path).json()} == {old_id, target_id}
    with factory() as db:
        assert db.scalar(select(LLMUsageEvent)).provider_account_id == old_id
        entry = db.scalar(select(audit_log.AuditLog).where(audit_log.AuditLog.action == "delete_llm_provider_account"))
        assert entry.target_id == str(unused_id)


def test_provider_account_delete_protects_prior_model_configuration():
    factory = _build_session_factory()
    client = _build_provider_test_client(factory, _create_admin(factory))
    old_id = _create_esm_account(client)
    target_id = _create_esm_account(client)
    created = client.post("/api/llm-providers/models", json=_esm_model_payload(old_id))
    assert created.status_code == 201
    model_path = f"/api/llm-providers/models/{created.json()['id']}"
    assert client.put(model_path, json={**_esm_model_payload(target_id), "is_enabled": False}).status_code == 200
    assert client.delete(model_path).status_code == 204
    for account_id in (old_id, target_id):
        blocked = client.delete(f"/api/llm-providers/accounts/{account_id}")
        assert blocked.status_code == 409 and "历史模型配置" in blocked.json()["detail"]


@pytest.mark.parametrize("operation", ["create", "reassign"])
@pytest.mark.parametrize("winner", ["delete", "write"])
def test_provider_account_delete_serializes_against_model_writes(tmp_path, monkeypatch, operation, winner):
    # Match the deployed SQLite setup where validation cannot rely on FK enforcement.
    engine = create_engine(f"sqlite:///{tmp_path / 'concurrency.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    client = _build_provider_test_client(factory, _create_admin(factory))
    account_id = _create_esm_account(client)
    account_path = f"/api/llm-providers/accounts/{account_id}"
    models_path = "/api/llm-providers/models"
    if operation == "reassign":
        source_id = _create_esm_account(client)
        seeded = client.post(models_path, json=_esm_model_payload(source_id))
        assert seeded.status_code == 201
        write = lambda: client.put(f"{models_path}/{seeded.json()['id']}", json=_esm_model_payload(account_id))
    else:
        write = lambda: client.post(models_path, json=_esm_model_payload(account_id))

    locked, competing, release = Event(), Event(), Event()
    original_lock = llm_provider._lock_provider_account

    def gate_first_writer(db, target_id):
        if locked.is_set():
            competing.set()
            return original_lock(db, target_id)
        original_lock(db, target_id)
        locked.set()
        assert release.wait(5)

    monkeypatch.setattr(llm_provider, "_lock_provider_account", gate_first_writer)
    delete_account = lambda: client.delete(account_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (delete_account, write) if winner == "delete" else (write, delete_account)
        first_response = pool.submit(first)
        try:
            assert locked.wait(5)
            second_response = pool.submit(second)
            assert competing.wait(5)
            assert not second_response.done()
        finally:
            release.set()
        statuses = (first_response.result().status_code, second_response.result().status_code)
    if winner == "delete":
        assert statuses == (204, 404)
        assert all(row["provider_account_id"] != account_id for row in client.get(models_path).json())
    else:
        assert statuses == (200 if operation == "reassign" else 201, 409)
        assert client.get(models_path).json()[0]["provider_account_id"] == account_id
    engine.dispose()


@pytest.mark.parametrize("legacy_key", ["glm-5.3-flash-chat", "qwen3.8-flash-vision"])
def test_admin_can_edit_existing_dotted_model_key_without_allowing_new_ones(legacy_key):
    factory = _build_session_factory()
    client = _build_provider_test_client(factory, _create_admin(factory))
    path = "/api/llm-providers/models"
    payload = _esm_model_payload(_create_esm_account(client))
    created = client.post(path, json=payload).json()
    with factory() as db:
        db.get(LLMModelConfig, created["id"]).model_key = legacy_key
        db.commit()
    existing = {**payload, "model_key": legacy_key, "display_name": "Updated"}
    model_path = f"{path}/{created['id']}"
    assert client.post(path, json=existing).status_code == 422
    response = client.put(model_path, json=existing)
    assert response.status_code == 200
    assert response.json()["model_key"] == legacy_key
    assert response.json()["display_name"] == "Updated"
    assert response.json()["provider_model"] == payload["provider_model"]
    rejected = client.put(model_path, json={**existing, "model_key": "new.invalid"})
    assert rejected.status_code == 422
    assert rejected.json()["detail"][0]["loc"] == ["body", "model_key"]
    assert client.get(path).json()[0]["model_key"] == legacy_key


def test_delete_archives_model_config_with_usage_history():
    session_factory = _build_session_factory()
    admin = _create_admin(session_factory)
    client = _build_provider_test_client(session_factory, admin)

    account_response = client.post(
        "/api/llm-providers/accounts",
        json={
            "provider_name": "minimax",
            "display_name": "MiniMax Token Plan",
            "base_url": "https://api.minimax.chat/v1",
            "api_key": "secret",
            "account_billing_type": "token_plan",
            "is_enabled": True,
        },
    )
    model_response = client.post(
        "/api/llm-providers/models",
        json={
            "model_key": "minimax-m27",
            "display_name": "MiniMax M2.7",
            "description": "高速答疑模型",
            "provider_account_id": account_response.json()["id"],
            "provider_model": "MiniMax-M2.7-highspeed",
            "is_enabled": False,
            "is_primary": False,
            "is_fallback": False,
            "sort_order": 10,
            "quota_policy": {
                "billing_mode": "request_count",
                "user_daily_request_limit": 20,
                "count_cache_hit": False,
            },
        },
    )
    model_id = model_response.json()["id"]
    account_id = account_response.json()["id"]
    actual_model = client.post("/api/llm-providers/models", json={
        **_esm_model_payload(account_id),
        "model_key": "historical-actual",
        "is_enabled": False,
    })
    assert actual_model.status_code == 201
    session = session_factory()
    try:
        # Simulate the legacy data that predates the model-key input restriction.
        session.get(LLMModelConfig, model_id).model_key = "minimax.m27"
        usage = LLMUsageEvent(
            user_id=admin.id,
            request_id="request-before-delete",
            model_config_id=model_id,
            provider_account_id=account_id,
            model_key="minimax.m27",
            actual_model_key="historical-actual",
            provider_name="minimax",
            provider_model="MiniMax-M2.7-highspeed",
            billing_mode="request_count",
            request_count=1,
            source="request_count",
        )
        session.add(usage)
        session.commit()
    finally:
        session.close()

    actual_id = actual_model.json()["id"]
    blockers = client.get("/api/llm-providers/models/routing").json()["delete_blockers"]
    assert blockers["minimax.m27"] == blockers["historical-actual"] == ["usage_history"]
    for archived_id in (model_id, actual_id):
        assert client.delete(f"/api/llm-providers/models/{archived_id}").status_code == 204
        assert client.post(f"/api/llm-providers/models/{archived_id}/probe").status_code == 404
    assert client.get("/api/llm-providers/models").json() == []
    assert client.get("/api/llm-providers/models/routing").json()["student_keys"] == []
    with session_factory() as db:
        assert db.get(LLMModelConfig, model_id).archived_at is not None
        assert db.get(LLMModelConfig, actual_id).archived_at is not None
        assert db.scalar(select(LLMUsageEvent.id)) is not None
        from backend.routers.llm_usage import usage_summary
        summary, = usage_summary(db, admin, date_=None)
        assert summary.model_key == "minimax.m27"
        assert summary.request_count == 1


    # A legacy key can be re-added against a different account while keeping the original ledger.
    new_account = _create_esm_account(client)
    payload = {
        **_esm_model_payload(new_account), "model_key": "minimax.m27",
        "display_name": "恢复后的模型", "is_enabled": True, "provider_model": "synthetic-new-upstream",
    }
    restored = client.post("/api/llm-providers/models", json=payload)
    assert restored.status_code == 201
    assert restored.json()["id"] == model_id
    assert restored.json()["display_name"] == "恢复后的模型"
    assert client.get("/api/llm-providers/models/routing").json()["student_keys"] == ["minimax.m27"]
    assert client.post("/api/llm-providers/models", json={**payload, "model_key": "unseen.dotted.key"}).status_code == 422
    with session_factory() as db:
        model = db.get(LLMModelConfig, model_id)
        usage = db.scalar(select(LLMUsageEvent))
        assert model.archived_at is None and model.provider_account_id == new_account
        assert model.provider_model == "synthetic-new-upstream"
        assert model.quota_policy.user_daily_request_limit == 100
        assert (usage.model_config_id, usage.provider_account_id, usage.request_count) == (model_id, account_id, 1)
        assert usage.model_key == "minimax.m27"



def test_empty_provider_account_api_key_is_rejected_on_create_and_ignored_on_update():
    session_factory = _build_session_factory()
    client = _build_provider_test_client(session_factory, _create_admin(session_factory))

    rejected = client.post(
        "/api/llm-providers/accounts",
        json={
            "provider_name": "minimax",
            "display_name": "MiniMax",
            "base_url": "https://api.minimax.chat/v1",
            "api_key": " ",
            "account_billing_type": "token_plan",
        },
    )
    assert rejected.status_code == 422

    created = client.post(
        "/api/llm-providers/accounts",
        json={
            "provider_name": "minimax",
            "display_name": "MiniMax",
            "base_url": "https://api.minimax.chat/v1",
            "api_key": "secret",
            "account_billing_type": "token_plan",
        },
    )
    account_id = created.json()["id"]

    updated = client.put(
        f"/api/llm-providers/accounts/{account_id}",
        json={
            "provider_name": "minimax",
            "display_name": "MiniMax Updated",
            "base_url": "https://api.minimax.chat/v1",
            "api_key": "",
            "account_billing_type": "token_plan",
            "is_enabled": True,
        },
    )

    assert updated.status_code == 200
    assert updated.json()["display_name"] == "MiniMax Updated"


def test_legacy_providers_do_not_route_answers_without_catalog_models(monkeypatch):
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        primary = LLMProviderConfig(
            name="Selected",
            base_url="https://selected.example/v1",
            api_key="selected-secret",
            model="selected-model",
            is_active=True,
        )
        fallback = LLMProviderConfig(
            name="Fallback",
            base_url="https://fallback.example/v1",
            api_key="fallback-secret",
            model="fallback-model",
            is_fallback=True,
        )
        session.add_all([primary, fallback])
        session.commit()
    finally:
        session.close()

    service = LLMService()
    monkeypatch.setattr(service, "_session_factory", session_factory)
    seen: list[tuple[str, str, str]] = []

    async def fake_stream(provider, messages) -> AsyncIterator[str]:
        seen.append((provider.name, provider.base_url or "", provider.model))
        yield "数据库模型响应"

    monkeypatch.setattr(service, "_stream_openai_compatible", fake_stream)

    async def collect_chunks() -> list[str]:
        return [chunk async for chunk in service.stream_response([{"role": "user", "content": "你好"}], "兜底")]

    with pytest.raises(LLMCallError):
        asyncio.run(collect_chunks())
    assert seen == []


@pytest.mark.parametrize(("keys", "partial", "expected"), [
    ([], False, ["primary"]),
    (["backup-2"], False, ["primary", "backup-2"]),
    (["backup-2", "backup-1"], False, ["primary", "backup-2", "backup-1"]),
    (["backup-2", "backup-1"], True, ["primary"]),
])
def test_answer_chain_only_retries_configured_models_before_output(monkeypatch, keys, partial, expected):
    factory = _build_session_factory()
    client = _build_provider_test_client(factory, _create_admin(factory))
    account_id = _create_esm_account(client)
    path = "/api/llm-providers/models"
    for key in ("primary", "backup-1", "backup-2", "unlisted"):
        assert client.post(path, json={
            **_esm_model_payload(account_id), "model_key": key, "provider_model": key,
            "is_primary": key == "primary", "is_fallback": key == "unlisted",
        }).status_code == 201
    assert client.put(f"{path}/routing", json={"answer_fallback_keys": keys}).status_code == 200
    service = LLMService()
    service._session_factory = factory
    monkeypatch.setattr(service.settings, "llm_primary_api_key", "synthetic-env-key")
    seen = []
    chunks = []

    async def fake_stream(provider, messages):
        seen.append(provider.model_key)
        if partial or provider.model_key == "backup-1":
            yield "先说说研究对象。"
        if provider.model_key != "backup-1":
            raise RuntimeError("synthetic upstream failure")

    monkeypatch.setattr(service, "_stream_openai_compatible", fake_stream)

    async def collect():
        async for chunk in service.stream_response([{"role": "user", "content": "如何求加速度？"}], ""):
            chunks.append(chunk)

    if partial or "backup-1" not in keys:
        with pytest.raises(LLMCallError):
            asyncio.run(collect())
    else:
        asyncio.run(collect())
    assert seen == expected
    assert chunks == (["先说说研究对象。"] if partial or "backup-1" in keys else [])


def test_llm_service_uses_selected_vision_model_for_image_understanding(monkeypatch):
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        account = LLMProviderAccount(
            provider_name="vision",
            display_name="Vision Provider",
            base_url="https://vision.example/v1",
            api_key="vision-secret",
            account_billing_type=AccountBillingType.PAY_AS_YOU_GO,
        )
        session.add(account)
        session.flush()
        model = LLMModelConfig(
            model_key="vision-model",
            display_name="Vision Model",
            provider_account_id=account.id,
            provider_model="vision-upstream",
            capability_vision=True,
            vision_understanding_priority=True,
            sort_order=10,
        )
        session.add(model)
        session.commit()
    finally:
        session.close()

    service = LLMService()
    monkeypatch.setattr(service, "_session_factory", session_factory)

    providers = service._image_completion_providers("vision-model")

    assert service.prefers_vision_understanding("vision-model") is True
    assert [(provider.name, provider.base_url, provider.model) for provider in providers] == [
        ("vision", "https://vision.example/v1", "vision-upstream")
    ]


def test_llm_service_exposes_builtin_student_chat_models(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(service, "_database_chat_model_options", lambda: None)

    options = service.chat_model_options()

    assert [
        (item["key"], item["name"], item["description"]) for item in options
    ] == [
        ("glm-5.3-flash-chat", "GLM-5.3-Flash", "高中答疑"),
    ]


def test_llm_service_rejects_stopped_builtin_local_vl_model():
    service = LLMService()

    with pytest.raises(ValueError, match="Unsupported chat model"):
        service.normalize_chat_model_key("qwen2.5-vl")


def test_llm_service_logs_empty_stream_failure(monkeypatch):
    service = LLMService()
    provider = ProviderState("minimax", "https://example.invalid", "synthetic", "MiniMax-M2.7-highspeed")
    monkeypatch.setattr(service, "_providers_for_chat_model", lambda model_key: [provider])
    warnings: list[str] = []

    async def fake_stream(provider, messages) -> AsyncIterator[str]:
        if False:
            yield ""

    monkeypatch.setattr(service, "_stream_openai_compatible", fake_stream)
    monkeypatch.setattr(
        llm_service_module.logger,
        "warning",
        lambda message, *args, **kwargs: warnings.append(message % args),
    )

    async def collect_chunks() -> list[str]:
        return [chunk async for chunk in service.stream_response([{"role": "user", "content": "看图"}], "兜底")]

    import pytest
    from backend.services.llm_service import LLMCallError
    with pytest.raises(LLMCallError, match="模型调用失败"):
        asyncio.run(collect_chunks())

    assert any("empty_stream" in item for item in warnings)
    assert any("MiniMax-M2.7-highspeed" in item for item in warnings)


def test_llm_service_requires_configured_vision_model_for_image_completion(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(service.settings, "llm_primary_api_key", "primary-secret")
    monkeypatch.setattr(service, "_database_image_provider_for_model", lambda model_key: [])
    seen: list[str] = []

    async def fake_complete(provider, messages):
        seen.append(provider.name)
        return "图片题干"

    monkeypatch.setattr(service, "_complete_openai_compatible", fake_complete)

    async def extract_text():
        return await service.extract_image_text(
            image_bytes=b"fake-image",
            mime_type="image/png",
            subject="数学",
        )

    assert asyncio.run(extract_text()) == ""
    assert seen == []


def test_llm_service_does_not_send_images_to_minimax_m2(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(service.settings, "llm_primary_api_key", "primary-secret")
    monkeypatch.setattr(service, "_database_image_provider_for_model", lambda model_key: [])
    seen: list[str] = []

    async def fake_complete(provider, messages):
        seen.append(provider.name)
        return "题干：已知函数图像经过点 A"

    monkeypatch.setattr(service, "_complete_openai_compatible", fake_complete)

    async def extract_text():
        return await service.extract_image_text(
            image_bytes=b"fake-image",
            mime_type="image/png",
            subject="数学",
        )

    assert asyncio.run(extract_text()) == ""
    assert seen == []


def test_llm_service_reports_chat_model_statuses(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(service, "_database_chat_model_options", lambda: None)

    async def fake_probe(provider):
        return True, ""

    monkeypatch.setattr(service, "_probe_openai_compatible", fake_probe)

    async def collect_statuses():
        return await service.chat_model_statuses(force_refresh=True)

    statuses = asyncio.run(collect_statuses())

    assert [(item["key"], item["status"], item["message"]) for item in statuses] == [
        ("glm-5.3-flash-chat", "unavailable", "模型未配置"),
    ]


def test_llm_service_model_statuses_do_not_probe_by_default(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(service, "_database_chat_model_options", lambda: None)

    async def fail_probe(provider):
        raise AssertionError("default model status checks must not call external providers")

    monkeypatch.setattr(service, "_probe_openai_compatible", fail_probe)

    async def collect_statuses():
        return await service.chat_model_statuses()

    statuses = asyncio.run(collect_statuses())

    assert [item["key"] for item in statuses] == ["glm-5.3-flash-chat"]
    assert {item["status"] for item in statuses} <= {"available", "unavailable"}


def test_llm_probe_uses_m2_completion_tokens_and_full_timeout(monkeypatch):
    service = LLMService()
    provider = ProviderState("minimax", "https://example.invalid", "synthetic", "MiniMax-M2.7-highspeed")
    provider.api_key = "primary-secret"
    captured: dict[str, object] = {}

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def post(self, url, *, headers, json):
            captured["url"] = url
            captured["payload"] = json
            return FakeResponse()

    monkeypatch.setattr("backend.services.llm_service.httpx.AsyncClient", FakeAsyncClient)

    async def check():
        return await service._probe_openai_compatible(provider)

    ok, message = asyncio.run(check())

    assert ok is True
    assert message == ""
    payload = captured["payload"]
    assert payload["max_completion_tokens"] == 8
    assert "max_tokens" not in payload
    assert captured["timeout"].connect == service.settings.llm_request_timeout_seconds


def test_llm_probe_reports_upstream_quota_separately_from_user_quota(monkeypatch):
    service = LLMService()
    provider = ProviderState("minimax", "https://example.invalid", "synthetic", "MiniMax-M2.7-highspeed")
    provider.api_key = "primary-secret"

    class FakeResponse:
        status_code = 402

        def raise_for_status(self):
            request = httpx.Request("POST", "https://provider.example/v1/chat/completions")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("payment required", request=request, response=response)

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def post(self, url, *, headers, json):
            return FakeResponse()

    monkeypatch.setattr("backend.services.llm_service.httpx.AsyncClient", FakeAsyncClient)

    async def check():
        return await service._probe_openai_compatible(provider)

    ok, message = asyncio.run(check())

    assert ok is False
    assert "上游模型额度不足或请求被上游限流" in message
    assert "你今天" not in message
