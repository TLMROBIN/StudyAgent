import asyncio
import json

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.config import Settings
from backend.database import Base
from backend.models.llm_account import AccountBillingType, LLMProviderAccount
from backend.models.llm_model import LLMModelConfig
from backend.models.system_config import SystemConfig
from backend.services.chat_routing_service import CHAT_ROUTING_KEY, ChatModelAssignments
from backend.services.metrics_service import chat_image_vision_call_failures_total
from backend.services.llm_service import ThinkingContentFilter
from backend.services import llm_service as llm_service_module
from backend.services.llm_service import LLMCallError, LLMService, LLMStreamEvent, LLMUsage, ProviderState


def _build_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    testing_session_local = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    return testing_session_local


def _add_account(session, *, provider_name: str, enabled: bool = True) -> LLMProviderAccount:
    account = LLMProviderAccount(
        provider_name=provider_name,
        display_name=provider_name.title(),
        base_url=f"https://{provider_name}.example/v1",
        api_key=f"{provider_name}-secret",
        account_billing_type=AccountBillingType.PAY_AS_YOU_GO,
        is_enabled=enabled,
    )
    session.add(account)
    session.flush()
    return account


@pytest.mark.parametrize("provider_name,model,expected", [
    ("302ai", "glm-5.3-flash", True),
    ("deepseek", "deepseek-v4-flash", True),
    ("zai", "glm-5.3-flash", False),
    ("minimax", "MiniMax-M3", False),
    ("deepseek", "deepseek-v4-pro", False),
])
def test_interactive_thinking_option_is_scoped_to_measured_text_routes(provider_name, model, expected):
    captured = []

    def handle(request):
        payload = json.loads(request.content)
        captured.append(payload)
        if payload["stream"]:
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"先确定条件。"}}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={"choices": [{"message": {"content": "先确定条件。"}}]})

    async def run():
        service = LLMService()
        provider = ProviderState(name=provider_name, model=model, base_url="https://example.test", api_key="secret")
        service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        service._vision_http_client = service._chat_http_client
        try:
            events = [e async for e in service._stream_openai_compatible_events(provider, [{"role": "user", "content": "分析条件"}])]
            assert events[0].content == "先确定条件。"
            await service._complete_openai_compatible(provider, [], client_kind="chat")
            await service._complete_openai_compatible(provider, [], client_kind="vision")
        finally:
            await service.aclose()

    asyncio.run(run())
    for payload in captured[:2]:
        assert (payload.get("thinking") == {"type": "disabled"}) == expected
    assert "thinking" not in captured[2]


@pytest.mark.parametrize("name,base_url,model,esm_thinking", [
    ("ESM", "https://model-router.edu-aliyun.com/v1", "qwen/qwen3.8-flash", True),
    ("esm", "https://model-router.edu-aliyun.com/v1", "qwen/qwen3.7-plus/v2", True),
    ("ESM", "https://example.test/v1", "qwen/qwen3.8-flash", False),
    ("other", "https://model-router.edu-aliyun.com/v1", "qwen/qwen3.8-flash", False),
    ("ESM", "https://model-router.edu-aliyun.com/v1", "qwen/qwen4-max/v1", False),
    ("minimax", "https://example.test/v1", "MiniMax-M3.1-Flash", False),
])
def test_esm_thinking_is_scoped_to_verified_models_and_endpoint(name, base_url, model, esm_thinking):
    sent = []

    def upstream(request):
        body = json.loads(request.content)
        sent.append(body)
        if body["stream"]:
            frames = [
                {"choices": [{"delta": {"reasoning_content": "private reasoning"}}]},
                {"choices": [{"delta": {"content": "<think>hidden analysis</think>先判断合力方向。"}}]},
            ]
            return httpx.Response(200, text="".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n")
        return httpx.Response(200, json={"choices": [{"message": {"content": "academic"}}]})

    async def run():
        service = LLMService()
        provider = ProviderState(name=name, base_url=base_url, model=model, api_key="fixture")
        service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        service._vision_http_client = service._chat_http_client
        try:
            for deep_reasoning in (False, True):
                messages = [{"role": "user", "content": "先判断受力。"}]
                if deep_reasoning:
                    messages[0]["content"] = [{"type": "text", "text": "先判断受力。"}, {
                        "type": "image_url", "image_url": {"url": "data:image/png;base64,fixture"},
                    }]
                events = [event async for event in service._stream_openai_compatible_events(
                    provider, messages, deep_reasoning=deep_reasoning,
                )]
                assert "private reasoning" not in "".join(event.content for event in events)
                assert [event.content for event in events if event.type == "chunk"] == ["先判断合力方向。"]
            await service._complete_openai_compatible(provider, [], client_kind="chat")
            await service._complete_openai_compatible(provider, [], client_kind="vision")
            assert await service._probe_openai_compatible(provider) == (True, "")
        finally:
            await service.aclose()

    asyncio.run(run())
    assert len(sent) == 5
    if esm_thinking:
        assert [body["enable_thinking"] for body in sent] == [False, True, False, False, False]
    else:
        assert all("enable_thinking" not in body for body in sent)
    if name == "minimax":
        assert [body.get("reasoning_effort") for body in sent] == ["low", "high", "low", "low", None]


def test_thinking_filter_strips_complete_think_block():
    content_filter = ThinkingContentFilter()
    output = content_filter.feed("<think>先分析</think>最终回答")
    output += content_filter.flush()
    assert output == "最终回答"


def test_deep_reasoning_stream_reports_activity_without_exposing_internal_text():
    captured = []

    def handle(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"reasoning_content":"内部推理和最终答案 SECRET"}}]}\n\ndata: {"choices":[{"delta":{"content":"先判断合力方向。"}}]}\n\ndata: [DONE]\n\n')

    async def run():
        service = LLMService()
        service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        provider = ProviderState(name="302ai", model="glm-5.3-flash", base_url="https://example.test", api_key="secret")
        service._providers_for_chat_model = lambda key: [provider]
        try:
            return [e async for e in service.stream_events([], "fallback", deep_reasoning=True)]
        finally:
            await service.aclose()

    events = asyncio.run(run())
    assert captured[0]["thinking"] == {"type": "enabled"}
    assert [e.type for e in events] == ["reasoning_progress", "chunk"]
    assert "SECRET" not in "".join(e.content for e in events)
    assert events[-1].content == "先判断合力方向。"


@pytest.mark.parametrize(("http_status", "business_code", "expected"), [
    (429, 1002, "upstream_busy"),
    (429, 1008, "upstream_quota"),
    (200, 1039, "upstream_busy"),
    (200, 1001, "upstream_connection_failed"),
    (200, 1004, "model_call_failed"),
])
def test_chat_stream_classifies_provider_failure(http_status, business_code, expected):
    async def run():
        service = LLMService()
        provider = ProviderState(name="minimax", model="fixture", base_url="https://fixture.invalid", api_key="fixture")
        payload = {"base_resp": {"status_code": business_code, "status_msg": "internal diagnostic"}}
        response = (
            httpx.Response(http_status, json=payload) if http_status != 200
            else httpx.Response(200, text=f"data: {json.dumps(payload)}\n\n")
        )
        service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response))
        try:
            with pytest.raises(LLMCallError) as error:
                await anext(service._stream_openai_compatible_events(provider, []))
            assert error.value.code == expected
            assert error.value.rejected_before_output == (expected == "upstream_busy")
            assert "internal diagnostic" not in error.value.public_message
        finally:
            await service.aclose()

    asyncio.run(run())


def test_chat_stream_rejects_unterminated_provider_text():
    async def run():
        service = LLMService()
        provider = ProviderState(name="minimax", model="fixture", base_url="https://fixture.invalid", api_key="fixture")
        frame = {"choices": [{"delta": {"content": "先画出受力图。"}}]}
        service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text=f"data: {json.dumps(frame)}\n\n")
        ))
        try:
            with pytest.raises(LLMCallError) as error:
                async for _ in service._stream_openai_compatible_events(provider, []):
                    pass
            assert error.value.code == "upstream_connection_failed"
        finally:
            await service.aclose()

    asyncio.run(run())


def test_rejection_from_fallback_does_not_make_an_earlier_timeout_retryable():
    async def run():
        service = LLMService()
        providers = [
            ProviderState(name="minimax", model="fixture", base_url=f"https://{host}.invalid", api_key="fixture")
            for host in ("primary", "fallback")
        ]
        service._providers_for_chat_model = lambda key: providers

        def respond(request):
            if request.url.host == "primary.invalid":
                raise httpx.ReadTimeout("fixture", request=request)
            return httpx.Response(429, json={"base_resp": {"status_code": 1002}})

        service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        try:
            with pytest.raises(LLMCallError) as error:
                await anext(service.stream_events([], ""))
            assert error.value.code == "upstream_busy"
            assert error.value.rejected_before_output is False
        finally:
            await service.aclose()

    asyncio.run(run())


def test_thinking_filter_handles_split_tags_across_chunks():
    content_filter = ThinkingContentFilter()
    output = content_filter.feed("<thi")
    output += content_filter.feed("nk>先分析")
    output += content_filter.feed("</thi")
    output += content_filter.feed("nk>最终")
    output += content_filter.feed("回答")
    output += content_filter.flush()
    assert output == "最终回答"


def test_leading_mode_tag_parser_strips_complete_tag():
    from backend.services.llm_service import LeadingModeTagParser

    parser = LeadingModeTagParser()
    mode, visible = parser.feed("<mode>fact</mode>直接结论。")

    assert mode == "fact"
    assert visible == "直接结论。"
    assert parser.flush() == ""


def test_leading_mode_tag_parser_handles_split_tag():
    from backend.services.llm_service import LeadingModeTagParser

    parser = LeadingModeTagParser()

    assert parser.feed("<mo") == (None, "")
    assert parser.feed("de>fa") == (None, "")
    assert parser.feed("ct</mode>结论") == ("fact", "结论")
    assert parser.feed("继续") == (None, "继续")


def test_leading_mode_tag_parser_defaults_to_guide_without_tag():
    from backend.services.llm_service import LeadingModeTagParser

    parser = LeadingModeTagParser()
    mode, visible = parser.feed("直接正文")

    assert mode == "guide"
    assert visible == "直接正文"


def test_leading_mode_tag_parser_flushes_partial_tag():
    from backend.services.llm_service import LeadingModeTagParser

    parser = LeadingModeTagParser()

    assert parser.feed("<mode>fa") == (None, "")
    assert parser.flush() == "<mode>fa"


def test_leading_mode_tag_parser_releases_overlong_prefix():
    from backend.services.llm_service import LeadingModeTagParser

    parser = LeadingModeTagParser()
    mode, visible = parser.feed(" " * 33)

    assert mode == "guide"
    assert visible == " " * 33


def test_stream_parser_reads_final_message_content_chunk(monkeypatch):
    service = LLMService()
    provider = ProviderState(
        name="minimax",
        base_url="https://api.example.test/v1",
        api_key="secret",
        model="MiniMax-M2.7-highspeed",
    )
    lines = [
        'data: {"choices":[{"delta":{"role":"assistant"},"finish_reason":null}]}',
        'data: {"choices":[{"finish_reason":"stop","message":{"content":"先看图中的已知条件。"}}]}',
        "data: [DONE]",
    ]

    class FakeStreamResponse:
        async def aclose(self):
            pass

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            for line in lines:
                yield line

    class FakeStreamContext:
        async def __aenter__(self):
            return FakeStreamResponse()

        async def __aexit__(self, exc_type, exc, tb):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        def stream(self, *args, **kwargs):
            return FakeStreamContext()

    monkeypatch.setattr(llm_service_module.httpx, "AsyncClient", FakeAsyncClient)

    async def collect_chunks():
        return [chunk async for chunk in service._stream_openai_compatible(provider, [{"role": "user", "content": "看图"}])]

    import asyncio

    assert asyncio.run(collect_chunks()) == ["先看图中的已知条件。"]


def test_stream_parser_handles_cumulative_delta_content(monkeypatch):
    service = LLMService()
    provider = ProviderState(
        name="minimax",
        base_url="https://api.example.test/v1",
        api_key="secret",
        model="MiniMax-M2.7-highspeed",
    )
    lines = [
        'data: {"choices":[{"delta":{"content":"先看"}}]}',
        'data: {"choices":[{"delta":{"content":"先看图中"}}]}',
        'data: {"choices":[{"delta":{"content":"先看图中的已知条件。"}}]}',
        "data: [DONE]",
    ]

    class FakeStreamResponse:
        async def aclose(self):
            pass

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            for line in lines:
                yield line

    class FakeStreamContext:
        async def __aenter__(self):
            return FakeStreamResponse()

        async def __aexit__(self, exc_type, exc, tb):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        def stream(self, *args, **kwargs):
            return FakeStreamContext()

    monkeypatch.setattr(llm_service_module.httpx, "AsyncClient", FakeAsyncClient)

    async def collect_text():
        chunks = [chunk async for chunk in service._stream_openai_compatible(provider, [{"role": "user", "content": "看图"}])]
        return "".join(chunks)

    import asyncio

    assert asyncio.run(collect_text()) == "先看图中的已知条件。"


def test_stream_events_emit_chunks_and_final_usage(monkeypatch):
    service = LLMService()
    provider = ProviderState(
        name="deepseek",
        base_url="https://api.example.test/v1",
        api_key="secret",
        model="deepseek-chat",
    )
    lines = [
        'data: {"choices":[{"delta":{"content":"先看"}}]}',
        'data: {"choices":[{"delta":{"content":"条件。"}}]}',
        'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":8,"total_tokens":20,"completion_tokens_details":{"reasoning_tokens":3},"prompt_cache_hit_tokens":2,"prompt_cache_miss_tokens":10}}',
        "data: [DONE]",
    ]
    captured_payloads: list[dict] = []

    class FakeStreamResponse:
        async def aclose(self):
            pass

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            for line in lines:
                yield line

    class FakeStreamContext:
        async def __aenter__(self):
            return FakeStreamResponse()

        async def __aexit__(self, exc_type, exc, tb):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        def stream(self, *args, **kwargs):
            captured_payloads.append(kwargs["json"])
            return FakeStreamContext()

    monkeypatch.setattr(llm_service_module.httpx, "AsyncClient", FakeAsyncClient)

    async def collect_events():
        return [
            event
            async for event in service._stream_openai_compatible_events(
                provider,
                [{"role": "user", "content": "看条件"}],
                max_completion_tokens=256,
            )
        ]

    import asyncio

    events = asyncio.run(collect_events())

    assert [(event.type, event.content) for event in events[:2]] == [("chunk", "先看"), ("chunk", "条件。")]
    assert events[-1].type == "usage"
    assert events[-1].usage.total_tokens == 20
    assert events[-1].usage.reasoning_tokens == 3
    assert captured_payloads[0]["stream_options"] == {"include_usage": True}
    assert captured_payloads[0]["max_completion_tokens"] == 256


def test_stream_response_fails_when_provider_only_emits_usage(monkeypatch):
    service = LLMService()
    provider = ProviderState(
        name="openrouter",
        base_url="https://api.example.test/v1",
        api_key="secret",
        model="deepseek/deepseek-v4-flash",
    )

    async def fake_stream_events(*args, **kwargs):
        yield LLMStreamEvent(type="usage", usage=LLMUsage(prompt_tokens=12, completion_tokens=0, total_tokens=12))

    monkeypatch.setattr(service, "chat_model_options", lambda: [{"key": "deepseek-v4-flash"}])
    monkeypatch.setattr(service, "_providers_for_chat_model", lambda model_key: [provider])
    monkeypatch.setattr(service, "_stream_openai_compatible_events", fake_stream_events)

    async def collect_chunks() -> list[str]:
        return [
            chunk
            async for chunk in service.stream_response(
                [{"role": "user", "content": "带电"}],
                "请继续说说你的想法。",
                model_key="deepseek-v4-flash",
            )
        ]

    with pytest.raises(LLMCallError, match="模型调用失败"):
        asyncio.run(collect_chunks())


def test_builtin_chat_models_do_not_include_stopped_local_vl_model(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(service, "_database_chat_model_options", lambda: None)

    options = service.chat_model_options()

    assert [item["key"] for item in options] == ["glm-5.3-flash-chat"]
    assert all("qwen2.5-vl" not in item["key"] for item in options)


def test_unspecified_chat_model_uses_first_enabled_model_when_default_is_unconfigured(monkeypatch):
    service = LLMService()
    monkeypatch.setattr(
        service,
        "chat_model_options",
        lambda: [{"key": "deepseek-v4-flash", "name": "DeepSeek V4 Flash", "description": ""}],
    )

    assert service.normalize_chat_model_key(None) == "deepseek-v4-flash"


def test_unspecified_chat_model_prefers_configured_primary_over_previous_default():
    session_factory = _build_session_factory()
    with session_factory() as session:
        account = _add_account(session, provider_name="minimax")
        session.add_all([
            LLMModelConfig(model_key="glm-5.3-flash-chat", display_name="GLM", provider_model="glm-5.3-flash",
                           provider_account_id=account.id, sort_order=1),
            LLMModelConfig(model_key="minimax-m3-1-flash", display_name="MiniMax", provider_model="MiniMax-M3.1-Flash",
                           provider_account_id=account.id, sort_order=100, is_primary=True),
        ])
        session.commit()

    service = LLMService()
    service._session_factory = session_factory
    assert service.normalize_chat_model_key(None) == "minimax-m3-1-flash"
    assert service.normalize_chat_model_key("glm-5.3-flash-chat") == "glm-5.3-flash-chat"
    provider = service._providers_for_chat_model(None)[0]
    assert service._interactive_text_options(provider) == {"reasoning_effort": "low"}
    assert service._interactive_text_options(provider, deep_reasoning=True) == {"reasoning_effort": "high"}


def test_image_attempts_follow_explicit_order_and_stop_at_first_success(monkeypatch):
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        text_account = _add_account(session, provider_name="text")
        selected_vision_account = _add_account(session, provider_name="selected-vision")
        fallback_account = _add_account(session, provider_name="fallback-vision")
        disabled_account = _add_account(session, provider_name="disabled-vision", enabled=False)
        session.add_all(
            [
                LLMModelConfig(
                    model_key="minimax-m27",
                    display_name="Text Model",
                    provider_account_id=text_account.id,
                    provider_model="text-upstream",
                    capability_text=True,
                    capability_vision=False,
                    sort_order=1,
                ),
                LLMModelConfig(
                    model_key="vision-selected",
                    display_name="Selected Vision",
                    provider_account_id=selected_vision_account.id,
                    provider_model="vision-selected-upstream",
                    capability_text=True,
                    capability_vision=True,
                    vision_understanding_priority=True,
                    sort_order=30,
                ),
                LLMModelConfig(
                    model_key="vision-fallback",
                    display_name="Fallback Vision",
                    provider_account_id=fallback_account.id,
                    provider_model="vision-fallback-upstream",
                    capability_text=True,
                    capability_vision=True,
                    sort_order=10,
                ),
                LLMModelConfig(
                    model_key="vision-disabled-account",
                    display_name="Disabled Account Vision",
                    provider_account_id=disabled_account.id,
                    provider_model="vision-disabled-upstream",
                    capability_text=True,
                    capability_vision=True,
                    sort_order=5,
                ),
            ]
        )
        session.commit()
    finally:
        session.close()

    service = LLMService()
    monkeypatch.setattr(service, "_session_factory", session_factory)

    assert [provider.model_key for provider in service._image_completion_providers("minimax-m27")] == ["vision-fallback"]
    seen = []

    async def fake_complete(provider, messages):
        seen.append(provider.model_key)
        if provider.model_key == "vision-selected":
            return "图中物块受到两个力。"
        return "没有收到图片"

    monkeypatch.setattr(service, "_complete_openai_compatible", fake_complete)

    def extract(key):
        return asyncio.run(service.extract_image_text(
            image_bytes=b"synthetic-image", mime_type="image/png", subject="物理", model_key=key,
        ))

    assignments = ChatModelAssignments(image_keys=["vision-fallback"])
    with session_factory() as db:
        db.add(SystemConfig(key=CHAT_ROUTING_KEY, value=assignments.model_dump_json()))
        db.commit()

    assert extract("minimax-m27") == ""
    assert seen == ["vision-fallback"]
    seen.clear()

    with session_factory() as db:
        assignments.image_keys = ["vision-disabled-account", "vision-fallback", "vision-selected"]
        db.get(SystemConfig, CHAT_ROUTING_KEY).value = assignments.model_dump_json()
        db.commit()

    assert extract("minimax-m27") == "图中物块受到两个力。"
    assert seen == ["vision-fallback", "vision-selected"]
    seen.clear()
    assert extract("vision-selected") == "图中物块受到两个力。"
    assert seen == ["vision-selected"]
    with session_factory() as db:
        db.get(SystemConfig, CHAT_ROUTING_KEY).value = ChatModelAssignments(image_keys=[]).model_dump_json()
        db.commit()
    assert extract("minimax-m27") == ""
    assert seen == ["vision-selected"]



def test_image_completion_provider_chain_is_empty_without_enabled_vision_models(monkeypatch):
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        text_account = _add_account(session, provider_name="text")
        disabled_account = _add_account(session, provider_name="disabled-account", enabled=False)
        session.add_all(
            [
                LLMModelConfig(
                    model_key="minimax-m27",
                    display_name="Text Model",
                    provider_account_id=text_account.id,
                    provider_model="text-upstream",
                    capability_text=True,
                    capability_vision=False,
                    sort_order=1,
                ),
                LLMModelConfig(
                    model_key="disabled-vision",
                    display_name="Disabled Vision",
                    provider_account_id=disabled_account.id,
                    provider_model="disabled-upstream",
                    capability_text=True,
                    capability_vision=True,
                    sort_order=2,
                ),
            ]
        )
        session.commit()
    finally:
        session.close()

    service = LLMService()
    monkeypatch.setattr(service, "_session_factory", session_factory)

    assert service._image_completion_providers("minimax-m27") == []
    assert service._image_completion_providers(None) == []


@pytest.mark.parametrize(("failure", "error_type", "code"), [
    (httpx.ReadTimeout("模拟私密正文"), TimeoutError, None),
    (LLMCallError("模拟私密正文", code="upstream_busy"), LLMCallError, "upstream_busy"),
])
def test_completion_can_report_terminal_provider_failure_without_logging_body(monkeypatch, failure, error_type, code):
    service = LLMService()
    providers = [
        ProviderState(name=name, base_url="https://synthetic.example", api_key="fixture", model=name)
        for name in ("first", "second")
    ]
    monkeypatch.setattr(service, "normalize_chat_model_key", lambda key: "test")
    monkeypatch.setattr(service, "_providers_for_chat_model", lambda key: providers)
    calls = []
    warnings = []
    monkeypatch.setattr(llm_service_module.logger, "warning", lambda message, *args: warnings.append(message % args))

    async def complete(provider, messages, **kwargs):
        calls.append(provider.name)
        raise failure

    monkeypatch.setattr(service, "_complete_openai_compatible", complete)
    with pytest.raises(error_type) as error:
        asyncio.run(service.complete_response([], raise_on_provider_failure=True))
    assert getattr(error.value, "code", None) == code
    assert calls == ["first", "second"]
    assert not warnings


def test_image_completion_logs_and_counts_http_failure(monkeypatch):
    service = LLMService()
    provider = ProviderState(
        name="vision",
        base_url="https://vision.example",
        api_key="vision-secret",
        model="vision-upstream",
    )
    warnings: list[str] = []
    monkeypatch.setattr(service, "_image_completion_providers", lambda model_key: [provider])

    async def fail_complete(provider, messages):
        request = httpx.Request("POST", "https://vision.example/v1/chat/completions")
        response = httpx.Response(401, request=request)
        raise httpx.HTTPStatusError("unauthorized", request=request, response=response)

    monkeypatch.setattr(service, "_complete_openai_compatible", fail_complete)
    monkeypatch.setattr(
        llm_service_module.logger,
        "warning",
        lambda message, *args, **kwargs: warnings.append(message % args),
    )
    counter = chat_image_vision_call_failures_total.labels(reason="http_4xx")
    before = counter._value.get()

    result = asyncio.run(
        service._generate_image_completion(
            prompt="识别图片",
            image_bytes=b"fake-image",
            mime_type="image/png",
            model_key="minimax-m27",
        )
    )

    assert result == ""
    assert counter._value.get() == before + 1
    log_text = "\n".join(warnings)
    assert "chat_image_vision_call_failure" in log_text
    assert "provider=vision" in log_text
    assert "model=vision-upstream" in log_text
    assert "error_type=HTTPStatusError" in log_text
    assert "http_status=401" in log_text


def test_summarize_academic_image_requests_structured_json(monkeypatch):
    service = LLMService()
    captured: dict[str, object] = {}

    async def fake_generate_image_completion(**kwargs) -> str:
        captured.update(kwargs)
        return "{}"

    monkeypatch.setattr(service, "_generate_image_completion", fake_generate_image_completion)

    result = asyncio.run(
        service.summarize_academic_image(
            image_bytes=b"fake-image",
            mime_type="image/png",
            subject="物理",
            user_text="帮我看看",
            ocr_text="R=10Ω",
            model_key="vision-model",
        )
    )

    assert result == "{}"
    prompt = str(captured["prompt"])
    assert "输出 JSON" in prompt
    assert "无 markdown 围栏" in prompt
    for field in [
        "is_academic",
        "subject_guess",
        "question_text",
        "known_conditions",
        "options",
        "formulas_latex",
        "diagrams",
        "handwriting",
        "printed_answer",
        "uncertainties",
        "quality_issues",
    ]:
        assert field in prompt
    assert "不要直接给最终答案" in prompt


def test_image_completion_uses_vision_specific_timeout(monkeypatch):
    service = LLMService()
    provider = ProviderState(
        name="vision",
        base_url="https://vision.example",
        api_key="vision-secret",
        model="vision-upstream",
    )
    captured: dict[str, object] = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "题干：如图所示。"}}]}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def post(self, url, *, headers, json, timeout):
            captured["url"] = url
            captured["payload"] = json
            captured["request_timeout"] = timeout
            return FakeResponse()

    monkeypatch.setattr(llm_service_module.httpx, "AsyncClient", FakeAsyncClient)

    result = asyncio.run(service._complete_openai_compatible(provider, [{"role": "user", "content": "识别图片"}]))

    assert result == "题干：如图所示。"
    assert captured["url"] == "https://vision.example/v1/chat/completions"
    assert captured["timeout"].connect == 60
    assert captured["timeout"].read == 60
    assert captured["request_timeout"].connect == 60
    assert captured["request_timeout"].read == 60


def test_image_completion_uses_chat_image_vision_timeout_setting(monkeypatch):
    service = LLMService()
    service.settings = Settings(CHAT_IMAGE_VISION_TIMEOUT_SECONDS=77)
    provider = ProviderState(
        name="vision",
        base_url="https://vision.example",
        api_key="vision-secret",
        model="vision-upstream",
    )
    captured: dict[str, object] = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "题干：如图所示。"}}]}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def post(self, url, *, headers, json, timeout):
            captured["request_timeout"] = timeout
            return FakeResponse()

    monkeypatch.setattr(llm_service_module.httpx, "AsyncClient", FakeAsyncClient)

    result = asyncio.run(service._complete_openai_compatible(provider, [{"role": "user", "content": "识别图片"}]))

    assert result == "题干：如图所示。"
    assert captured["timeout"].connect == 77
    assert captured["timeout"].read == 77
    assert captured["request_timeout"].connect == 77
    assert captured["request_timeout"].read == 77


def test_llm_service_reuses_purpose_specific_http_clients_and_closes_them(monkeypatch):
    service = LLMService()
    clients: list[object] = []

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            self.timeout = timeout
            self.is_closed = False
            clients.append(self)

        async def aclose(self):
            self.is_closed = True

    monkeypatch.setattr(llm_service_module.httpx, "AsyncClient", FakeAsyncClient)

    async def exercise_pool():
        chat_first = await service._get_chat_http_client()
        chat_second = await service._get_chat_http_client()
        vision_first = await service._get_vision_http_client()
        vision_second = await service._get_vision_http_client()
        assert chat_first is chat_second
        assert vision_first is vision_second
        assert chat_first is not vision_first
        await service.aclose()

    asyncio.run(exercise_pool())

    assert len(clients) == 2
    assert clients[0].timeout.connect == service.settings.llm_request_timeout_seconds
    assert clients[1].timeout.connect == service.settings.effective_chat_image_vision_timeout_seconds
    assert all(client.is_closed for client in clients)
    assert service._chat_http_client is None
    assert service._vision_http_client is None


def test_stream_events_pass_subject_llm_params_to_payload(monkeypatch):
    service = LLMService()
    provider = ProviderState(
        name="deepseek",
        base_url="https://api.example.test/v1",
        api_key="secret",
        model="deepseek-chat",
    )
    lines = ['data: {"choices":[{"delta":{"content":"好"}}]}', "data: [DONE]"]
    captured_payloads: list[dict] = []

    class FakeStreamResponse:
        async def aclose(self):
            pass

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            for line in lines:
                yield line

    class FakeStreamContext:
        async def __aenter__(self):
            return FakeStreamResponse()

        async def __aexit__(self, exc_type, exc, tb):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        def stream(self, *args, **kwargs):
            captured_payloads.append(kwargs["json"])
            return FakeStreamContext()

    monkeypatch.setattr(llm_service_module.httpx, "AsyncClient", FakeAsyncClient)

    import asyncio

    async def run_once(**kwargs):
        return [
            event
            async for event in service._stream_openai_compatible_events(
                provider,
                [{"role": "user", "content": "看条件"}],
                **kwargs,
            )
        ]

    # 分学科参数透传
    asyncio.run(run_once(temperature=0.15, top_p=0.95))
    assert captured_payloads[-1]["temperature"] == 0.15
    assert captured_payloads[-1]["top_p"] == 0.95

    # 不传 → 保持默认 0.3，且 payload 不含 top_p（现行为不变）
    asyncio.run(run_once())
    assert captured_payloads[-1]["temperature"] == 0.3
    assert "top_p" not in captured_payloads[-1]


@pytest.mark.parametrize("layer", ["events", "text", "provider", "router"])
@pytest.mark.parametrize("termination", ["close", "cancel_scope_close", "cancel_pending"])
def test_stream_early_close_releases_http_response_before_return(monkeypatch, layer, termination):
    """Stopping an outer generator must close the actual HTTP response immediately."""
    import anyio
    from backend.routers import chat as chat_router

    async def run():
        closed = []

        class OpenResponse(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield 'data: {"choices":[{"delta":{"content":"先判断受力方向。"}}]}\n\n'.encode()
                await asyncio.Event().wait()

            async def aclose(self):
                # Real network close needs an await, including inside a cancelled
                # Starlette/AnyIO disconnect scope.
                await asyncio.sleep(0)
                closed.append(True)

        service = LLMService()
        provider = ProviderState(name="test", model="test", base_url="https://example.test", api_key="secret")
        monkeypatch.setattr(service, "_providers_for_chat_model", lambda key: [provider])
        monkeypatch.setattr(chat_router, "llm_service", service)
        service._chat_http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=OpenResponse()))
        )
        if layer == "events":
            stream = service.stream_events([], "fallback")
        elif layer == "text":
            stream = service.stream_response([], "fallback")
        elif layer == "provider":
            stream = service._stream_openai_compatible(provider, [])
        else:
            stream = chat_router._stream_llm_events([], "fallback", model_key=service.normalize_chat_model_key(None))
        try:
            with anyio.CancelScope() as scope:
                await anext(stream)
                if termination == "cancel_pending":
                    with anyio.move_on_after(0.01):
                        await anext(stream)
                else:
                    if termination == "cancel_scope_close":
                        scope.cancel()
                    await stream.aclose()
            assert closed == [True]
        finally:
            await service.aclose()

    asyncio.run(run())


def test_early_stop_returns_real_single_connection_pool_slot(monkeypatch):
    """A one-slot TCP pool remains usable across repeated incomplete streams."""
    from backend.routers import chat as chat_router

    async def run():
        writers = set()

        async def serve(reader, writer):
            writers.add(writer)
            try:
                await reader.readuntil(b"\r\n\r\n")
                body = 'data: {"choices":[{"delta":{"content":"先判断条件。"}}]}\n\n'.encode()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
                writer.write(f"{len(body):x}\r\n".encode() + body + b"\r\n")
                await writer.drain()
                # Never finish the response. Early client cleanup must release it.
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()
                writers.discard(writer)

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        service = LLMService()
        provider = ProviderState(name="test", model="test", base_url=f"http://127.0.0.1:{port}", api_key="secret")
        monkeypatch.setattr(service, "_providers_for_chat_model", lambda key: [provider])
        monkeypatch.setattr(chat_router, "llm_service", service)
        service._chat_http_client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=1), timeout=httpx.Timeout(1, pool=0.05), trust_env=False,
        )
        try:
            for _ in range(8):
                stream = chat_router._stream_llm_events([], "fallback", model_key=service.normalize_chat_model_key(None))
                event = await asyncio.wait_for(anext(stream), 1)
                assert event.content == "先判断条件。"
                await stream.aclose()
        finally:
            await service.aclose()
            server.close()
            await server.wait_closed()
            for writer in list(writers):
                writer.close()

    asyncio.run(run())
