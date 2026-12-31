from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from base64 import b64encode
import asyncio
from hashlib import sha256
from io import BytesIO
import json
import logging
import re
from time import monotonic
from typing import TYPE_CHECKING, AsyncIterator, Literal

import httpx
from anyio import CancelScope
from PIL import Image
from sqlalchemy import select

from backend.services.chat_routing_service import effective_image_keys, read_chat_assignments
from backend.services.first_refusal_audit import record_model
from backend.services.llm_quota_service import QuotaSettlementError
from backend.config import get_settings
from backend.database import SessionLocal
from backend.services.metrics_service import (
    chat_image_vision_call_failures_total,
    chat_topic_provider_requests_total,
    chat_topic_provider_tokens_total,
    llm_stream_provider_failure_total,
)
from backend.subjects import DIRECT_IMAGE_SUBJECT_GUIDANCE

if TYPE_CHECKING:
    from backend.models.llm_model import LLMModelConfig

logger = logging.getLogger(__name__)


def chat_model_menu_query():
    from backend.models.llm_model import LLMModelConfig

    return (
        select(LLMModelConfig)
        .where(LLMModelConfig.archived_at.is_(None), LLMModelConfig.is_enabled.is_(True), LLMModelConfig.capability_text.is_(True))
        .order_by(LLMModelConfig.is_primary.desc(), LLMModelConfig.sort_order.asc(), LLMModelConfig.id.asc())
    )

OPEN_THINK_TAG = "<think>"
CLOSE_THINK_TAG = "</think>"
NO_IMAGE_RECEIVED_PATTERNS = [
    re.compile(pattern)
    for pattern in [
        r"(?:没有|未|没)收到.*图片",
        r"(?:没有|未|没)看到.*图片",
        r"看不到.*图片",
        r"无法(?:查看|识别|读取|看清).*图片",
        r"不能(?:看到|查看|识别|读取).*图片",
        r"请(?:重新)?上传.*图片",
        r"图片.*(?:未|没有|没)提供",
    ]
]


@asynccontextmanager
async def closing_llm_stream(stream):
    """Propagate early exits through nested generators to the pooled response.

    A disconnect cancels the surrounding AnyIO scope; network cleanup must still
    finish before another request can reuse the pool slot.
    """
    try:
        yield stream
    finally:
        with CancelScope(shield=True):
            await stream.aclose()


def _partial_tag_suffix_length(text: str, tag: str) -> int:
    max_size = min(len(text), len(tag) - 1)
    for size in range(max_size, 0, -1):
        if text.endswith(tag[:size]):
            return size
    return 0


def _content_text(content: object) -> str:
    if isinstance(content, list):
        return "".join(
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict)
        )
    return str(content or "")


class ThinkingContentFilter:
    def __init__(self) -> None:
        self.buffer = ""
        self.inside_think = False

    def feed(self, text: str) -> str:
        if not text:
            return ""
        self.buffer += text
        visible_parts: list[str] = []

        while self.buffer:
            if self.inside_think:
                close_index = self.buffer.find(CLOSE_THINK_TAG)
                if close_index == -1:
                    keep = _partial_tag_suffix_length(self.buffer, CLOSE_THINK_TAG)
                    self.buffer = self.buffer[-keep:] if keep else ""
                    break
                self.buffer = self.buffer[close_index + len(CLOSE_THINK_TAG) :]
                self.inside_think = False
                continue

            open_index = self.buffer.find(OPEN_THINK_TAG)
            if open_index != -1:
                if open_index > 0:
                    visible_parts.append(self.buffer[:open_index])
                self.buffer = self.buffer[open_index + len(OPEN_THINK_TAG) :]
                self.inside_think = True
                continue

            keep = max(
                _partial_tag_suffix_length(self.buffer, OPEN_THINK_TAG),
                _partial_tag_suffix_length(self.buffer, CLOSE_THINK_TAG),
            )
            emit_upto = len(self.buffer) - keep
            if emit_upto > 0:
                visible_parts.append(self.buffer[:emit_upto])
                self.buffer = self.buffer[emit_upto:]
            else:
                break

        return "".join(visible_parts)

    def flush(self) -> str:
        if self.inside_think:
            self.buffer = ""
            return ""

        keep = max(
            _partial_tag_suffix_length(self.buffer, OPEN_THINK_TAG),
            _partial_tag_suffix_length(self.buffer, CLOSE_THINK_TAG),
        )
        if keep:
            self.buffer = self.buffer[:-keep]

        output = self.buffer
        self.buffer = ""
        return output


class LeadingModeTagParser:
    """Parse and strip a leading <mode>fact|guide</mode> tag from a stream."""

    MAX_BUFFER_CHARS = 32
    FACT_TAG = "<mode>fact</mode>"
    GUIDE_TAG = "<mode>guide</mode>"
    TAG_RE = re.compile(r"^\s*<mode>(fact|guide)</mode>")

    def __init__(self) -> None:
        self.buffer = ""
        self.resolved_mode: str | None = None

    def feed(self, text: str) -> tuple[str | None, str]:
        if not text:
            return None, ""
        if self.resolved_mode is not None:
            return None, text

        self.buffer += text
        match = self.TAG_RE.match(self.buffer)
        if match:
            self.resolved_mode = match.group(1)
            visible = self.buffer[match.end() :]
            self.buffer = ""
            return self.resolved_mode, visible

        stripped = self.buffer.lstrip()
        if len(self.buffer) > self.MAX_BUFFER_CHARS:
            return self._resolve_without_tag()
        if not stripped or self.FACT_TAG.startswith(stripped) or self.GUIDE_TAG.startswith(stripped):
            return None, ""
        return self._resolve_without_tag()

    def flush(self) -> str:
        if self.resolved_mode is not None:
            output = self.buffer
            self.buffer = ""
            return output
        self.resolved_mode = "guide"
        output = self.buffer
        self.buffer = ""
        return output

    def _resolve_without_tag(self) -> tuple[str, str]:
        self.resolved_mode = "guide"
        visible = self.buffer
        self.buffer = ""
        return self.resolved_mode, visible


@dataclass
class ProviderState:
    name: str
    base_url: str | None
    api_key: str | None
    model: str
    failures: int = 0
    open_until: datetime | None = None
    model_key: str | None = None
    account_id: int | None = None

    @property
    def available(self) -> bool:
        return self.open_until is None or self.open_until <= datetime.now(UTC)


@dataclass(frozen=True)
class ExactChatModel:
    config_id: int
    account_id: int
    model_key: str
    provider_model: str
    provider_name: str
    endpoint_digest: str

    @classmethod
    def from_config(cls, config: LLMModelConfig) -> ExactChatModel:
        return cls(
            config.id, config.provider_account_id, config.model_key,
            config.provider_model, config.provider_account.provider_name,
            sha256((config.provider_account.base_url or "").encode()).hexdigest(),
        )


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    reasoning_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0


@dataclass
class LLMStreamEvent:
    type: Literal["chunk", "usage", "reasoning_progress", "incomplete"]
    content: str = ""
    usage: LLMUsage | None = None
    provider_name: str = ""
    provider_model: str = ""
    model_key: str | None = None
    used_fallback: bool = False


def _incomplete_output(reasons: Iterable[str | None]) -> bool:
    return any(reason in ("length", "max_tokens", "content_filter") for reason in reasons)


MODEL_CALL_FAILED_MESSAGE = "模型调用失败，请联系管理员老师或稍后再试。"
MATH_FOLLOWUP_REPAIR_CODE = "math_followup_repair_unavailable"


class LLMCallError(RuntimeError):
    """A provider failure must never masquerade as a teaching response."""

    def __init__(
        self, message: str = MODEL_CALL_FAILED_MESSAGE, *,
        code: str = "model_call_failed", http_status: int | None = None, business_code: int | None = None,
        rejected_before_output: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code if code in _CHAT_FAILURE_MESSAGES else "model_call_failed"
        self.http_status = http_status
        self.business_code = business_code
        self.rejected_before_output = rejected_before_output

    @property
    def public_message(self) -> str:
        return _CHAT_FAILURE_MESSAGES.get(self.code, MODEL_CALL_FAILED_MESSAGE)


_CHAT_FAILURE_MESSAGES = {
    MATH_FOLLOWUP_REPAIR_CODE: (
        "这一步暂时没能生成合适的引导。可以稍后重试，或说明你卡在上一问的哪一步。"
        "草稿已保留，本次不扣今日额度。"
    ),
    "selected_model_unavailable": "所选模型暂不可用，可以重试或切换模型。",
    "upstream_busy": "答疑服务暂时繁忙，请稍后重试。",
    "upstream_quota": "所选模型暂时不可用，请切换模型或联系老师。",
    "upstream_connection_failed": "答疑服务连接中断或超时，请稍后重试。",
}


def _chat_provider_failure(
    provider_name: str, *, http_status: int | None = None, payload: dict | None = None
) -> LLMCallError:
    base_resp = (payload or {}).get("base_resp")
    raw_code = str(base_resp.get("status_code", "")) if isinstance(base_resp, dict) else ""
    business_code = int(raw_code) if re.fullmatch(r"[0-9]{1,6}", raw_code) else None
    code = "model_call_failed"
    if provider_name.lower() == "minimax" and business_code == 1008:
        code = "upstream_quota"
    elif provider_name.lower() == "minimax" and business_code == 1001:
        code = "upstream_connection_failed"
    elif provider_name.lower() == "minimax" and business_code in {1002, 1039}:
        code = "upstream_busy"
    elif http_status == 429:
        code = "upstream_busy"
    return LLMCallError(
        _CHAT_FAILURE_MESSAGES.get(code, MODEL_CALL_FAILED_MESSAGE),
        code=code, http_status=http_status, business_code=business_code,
        rejected_before_output=code == "upstream_busy",
    )


class LLMService:
    DEFAULT_CHAT_MODEL_KEY = "glm-5.3-flash-chat"

    def __init__(self) -> None:
        settings = get_settings()
        self.settings = settings
        self._session_factory = SessionLocal
        self._model_status_cache: dict[str, tuple[datetime, dict[str, str]]] = {}
        self._model_status_ttl_seconds = 300
        self._chat_http_client: httpx.AsyncClient | None = None
        self._vision_http_client: httpx.AsyncClient | None = None

    async def _get_chat_http_client(self) -> httpx.AsyncClient:
        if self._chat_http_client is None or getattr(self._chat_http_client, "is_closed", False):
            timeout = httpx.Timeout(float(self.settings.llm_request_timeout_seconds))
            self._chat_http_client = httpx.AsyncClient(timeout=timeout)
        return self._chat_http_client

    async def _get_vision_http_client(self) -> httpx.AsyncClient:
        if self._vision_http_client is None or getattr(self._vision_http_client, "is_closed", False):
            timeout = httpx.Timeout(float(self.settings.effective_chat_image_vision_timeout_seconds))
            self._vision_http_client = httpx.AsyncClient(timeout=timeout)
        return self._vision_http_client

    async def aclose(self) -> None:
        clients = (self._chat_http_client, self._vision_http_client)
        self._chat_http_client = None
        self._vision_http_client = None
        for client in clients:
            if client is not None and not getattr(client, "is_closed", False):
                await client.aclose()

    def chat_model_options(self) -> list[dict[str, str]]:
        configured = self._database_chat_model_options()
        if configured is not None:
            return configured
        return [
            {
                "key": self.DEFAULT_CHAT_MODEL_KEY,
                "name": "GLM-5.3-Flash",
                "description": "高中答疑",
            },
        ]

    def normalize_chat_model_key(self, model_key: str | None) -> str:
        options = self.chat_model_options()
        allowed = {item["key"] for item in options}
        candidate = (model_key or "").strip()
        if not candidate:
            candidate = options[0]["key"] if options else self.DEFAULT_CHAT_MODEL_KEY
        if candidate not in allowed:
            raise ValueError(f"Unsupported chat model: {candidate}")
        return candidate

    def _providers_for_chat_model(self, model_key: str | None) -> list[ProviderState]:
        selected_key = self.normalize_chat_model_key(model_key)
        return self._database_providers_for_model(selected_key)

    def supports_deep_reasoning(self, model_key: str | None) -> bool:
        try:
            providers = self._providers_for_chat_model(model_key)
        except ValueError:
            return False
        return bool(providers and self._interactive_text_options(providers[0], deep_reasoning=True))

    def chat_menu_reasoning(self, models: list[LLMModelConfig]) -> list[dict]:
        result = []
        for model in models:
            account = model.provider_account
            options = {}
            if account and account.is_enabled:
                options = self._model_reasoning_options(
                    account.provider_name, account.base_url, model.provider_model, deep_reasoning=True,
                )
            result.append(options)
        return result

    async def chat_model_statuses(self, *, force_refresh: bool = False) -> list[dict[str, str]]:
        statuses: list[dict[str, str]] = []
        for option in self.chat_model_options():
            key = option["key"]
            cached = self._model_status_cache.get(key)
            if cached and not force_refresh:
                checked_at, status = cached
                if (datetime.now(UTC) - checked_at).total_seconds() < self._model_status_ttl_seconds:
                    statuses.append(status)
                    continue

            status = (
                await self._check_chat_model_status(key)
                if force_refresh
                else self._configured_chat_model_status(key)
            )
            candidates = self._database_providers_for_model(key, strict_model=True)
            status["explicit_status"] = (
                "available" if any(p.available and p.base_url and p.api_key for p in candidates) else "unavailable"
            )
            self._model_status_cache[key] = (datetime.now(UTC), status)
            statuses.append(status)
        return statuses

    def _configured_chat_model_status(self, model_key: str) -> dict[str, str]:
        providers = self._providers_for_chat_model(model_key)
        if not providers:
            return {"key": model_key, "status": "unavailable", "message": "模型未配置"}

        has_configured_provider = False
        for provider in providers:
            if not provider.base_url or not provider.api_key:
                continue
            has_configured_provider = True
            if provider.available:
                return {"key": model_key, "status": "available", "message": ""}

        if has_configured_provider:
            return {"key": model_key, "status": "unavailable", "message": "模型服务暂时熔断"}
        return {"key": model_key, "status": "unavailable", "message": "模型未配置"}

    async def _check_chat_model_status(self, model_key: str) -> dict[str, str]:
        providers = self._providers_for_chat_model(model_key)
        if not providers:
            return {"key": model_key, "status": "unavailable", "message": "模型未配置"}

        failure_message = ""
        for provider in providers:
            ok, message = await self._probe_openai_compatible(provider)
            if ok:
                return {"key": model_key, "status": "available", "message": ""}
            failure_message = failure_message or message
        return {"key": model_key, "status": "unavailable", "message": failure_message or "模型不可用"}

    async def _probe_openai_compatible(self, provider: ProviderState) -> tuple[bool, str]:
        if not provider.base_url or not provider.api_key:
            return False, "模型未配置"
        if not provider.available:
            return False, "模型服务暂时熔断"

        headers = {"Authorization": f"Bearer {provider.api_key}", "Content-Type": "application/json"}
        payload = {
            "model": provider.model,
            "messages": [{"role": "user", "content": "ping"}],
            "temperature": 0,
            "stream": False,
            "max_completion_tokens": 8,
        }
        options = self._interactive_text_options(provider)
        if "enable_thinking" in options:
            payload["enable_thinking"] = options["enable_thinking"]
        url = self._chat_completions_url(provider.base_url)
        try:
            client = await self._get_chat_http_client()
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            return True, ""
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if status_code in {401, 403}:
                return False, "认证失败"
            if status_code in {402, 429}:
                return False, "上游模型额度不足或请求被上游限流，请联系管理员检查供应商账户额度，或切换其他模型。"
            if status_code >= 500:
                return False, "模型服务异常"
            return False, f"模型服务返回 {status_code}"
        except httpx.TimeoutException:
            return False, "模型探测超时"
        except httpx.HTTPError:
            return False, "连接失败或服务未运行"

    async def probe_saved_model(self, provider: ProviderState, *, text: bool, vision: bool) -> dict:
        async def run_probe(mode: str, enabled: bool) -> dict:
            if not enabled:
                return {"status": "untested", "detail": "此能力未配置", "elapsed_ms": None}
            started = monotonic()
            try:
                async with asyncio.timeout(8):
                    if mode == "text":
                        messages = [{"role": "user", "content": "Reply with OK only."}]
                        async with closing_llm_stream(self._stream_openai_compatible_events(
                            provider, messages, temperature=0, max_completion_tokens=16,
                        )) as events:
                            success = False
                            async for event in events:
                                success |= event.type == "chunk" and bool(event.content.strip())
                        error = "未收到可显示的流式文本，请检查模型和流式协议"
                    else:
                        with BytesIO() as image:
                            Image.new("RGB", (64, 64), "blue").save(image, format="PNG")
                            image_url = self._image_data_url(image_bytes=image.getvalue(), mime_type="image/png")
                        answer = await self._complete_openai_compatible(
                            provider,
                            [{"role": "user", "content": [
                                {"type": "text", "text": "Name the dominant color of this image in English. Reply with one word."},
                                {"type": "image_url", "image_url": {"url": image_url}},
                            ]}],
                            # Providers can spend completion tokens on reasoning before emitting the color.
                            max_completion_tokens=256, temperature=0,
                        )
                        success = answer.strip().lower().strip(".!") == "blue"
                        error = "未识别合成图片的颜色，请检查上游可见输出和 image_url 数据地址兼容性"
            except (TimeoutError, httpx.TimeoutException):
                success, error = False, "上游请求超时，请检查供应商服务并稍后重试"
            except (httpx.HTTPStatusError, LLMCallError) as exc:
                status_code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else exc.http_status
                success = False
                error = {
                    400: "上游拒绝请求，请核对模型标识和请求协议",
                    401: "上游认证失败，请检查供应商 API Key",
                    403: "上游拒绝授权，请检查账户与模型权限",
                    404: "上游端点或模型不存在，请核对 Base URL 和上游模型名",
                    429: "上游限流或额度不足，请检查供应商额度并稍后重试",
                }.get(status_code, "上游返回异常，请检查供应商服务及协议")
            except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError):
                success, error = False, "连接失败或响应格式异常，请检查 Base URL 和供应商服务"
            return {
                "status": "passed" if success else "failed",
                "detail": "" if success else error,
                "elapsed_ms": round((monotonic() - started) * 1000),
            }

        text_result, vision_result = await asyncio.gather(run_probe("text", text), run_probe("vision", vision))
        return {"text": text_result, "vision": vision_result}

    def _database_chat_model_options(self) -> list[dict[str, str]] | None:
        from backend.models.llm_model import LLMModelConfig

        try:
            with self._session_factory() as session:
                rows = session.scalars(chat_model_menu_query()).all()
                if not rows:
                    archived_default = session.scalar(select(LLMModelConfig.id).where(
                        LLMModelConfig.model_key == self.DEFAULT_CHAT_MODEL_KEY,
                        LLMModelConfig.archived_at.is_not(None),
                    ))
                    return [] if archived_default is not None else None
                return [
                    {"key": item.model_key, "name": item.display_name, "description": item.description}
                    for item in rows
                ]
        except Exception:
            return None

    def _database_providers_for_model(
        self, model_key: str, *, strict_model: bool = False, input_topic: bool = False,
    ) -> list[ProviderState]:
        from backend.models.llm_model import LLMModelConfig

        try:
            with self._session_factory() as session:
                fallbacks = [] if input_topic else read_chat_assignments(session).answer_fallback_keys
                keys = list(dict.fromkeys((model_key, *fallbacks)))
                models = self._active_models_by_key(session, keys, LLMModelConfig.capability_text)
                selected = models.get(model_key)
                if selected is None or (strict_model and selected.provider_account is None):
                    return []
                providers = []
                for key in keys:
                    item = models.get(key)
                    if item is None or not item.provider_account or not item.provider_account.is_enabled:
                        continue
                    if strict_model and key != model_key and (
                        item.provider_account.provider_name != selected.provider_account.provider_name
                        or item.provider_model != selected.provider_model
                        or item.provider_account_id == selected.provider_account_id
                    ):
                        continue
                    providers.append(self._provider_for_config(item))
                return providers
        except Exception:
            logger.exception("Could not read text model routing")
            return []

    @staticmethod
    def _active_models_by_key(session, keys, capability):
        from sqlalchemy.orm import selectinload

        from backend.models.llm_model import LLMModelConfig

        rows = session.scalars(
            select(LLMModelConfig)
            .options(selectinload(LLMModelConfig.provider_account))
            .where(
                LLMModelConfig.model_key.in_(keys),
                LLMModelConfig.archived_at.is_(None),
                LLMModelConfig.is_enabled.is_(True),
                capability.is_(True),
            )
        )
        return {model.model_key: model for model in rows}

    @staticmethod
    def _provider_for_config(item: LLMModelConfig) -> ProviderState:
        account = item.provider_account
        return ProviderState(
            name=account.provider_name, base_url=account.base_url, api_key=account.api_key,
            model=item.provider_model, model_key=item.model_key, account_id=account.id,
        )

    def prefers_vision_understanding(self, model_key: str | None) -> bool:
        if not model_key:
            return False
        try:
            from sqlalchemy import select

            from backend.models.llm_model import LLMModelConfig

            session = self._session_factory()
            try:
                selected = session.scalar(
                    select(LLMModelConfig).where(
                        LLMModelConfig.model_key == model_key,
                        LLMModelConfig.is_enabled.is_(True),
                        LLMModelConfig.capability_vision.is_(True),
                        LLMModelConfig.archived_at.is_(None),
                        LLMModelConfig.vision_understanding_priority.is_(True),
                    )
                )
                return selected is not None
            finally:
                session.close()
        except Exception:
            return False

    def _database_image_provider_for_model(self, model_key: str | None) -> list[ProviderState]:
        from backend.models.llm_model import LLMModelConfig

        try:
            with self._session_factory() as session:
                keys = effective_image_keys(session, read_chat_assignments(session))
                models = self._active_models_by_key(
                    session, [model_key, *keys] if model_key else keys, LLMModelConfig.capability_vision,
                )
                selected = models.get(model_key)
                if selected and selected.vision_understanding_priority:
                    keys = list(dict.fromkeys((selected.model_key, *keys)))
                return [
                    self._provider_for_config(item)
                    for key in keys
                    if (item := models.get(key)) is not None
                    and item.provider_account and item.provider_account.is_enabled
                ]
        except Exception:
            logger.exception("Could not read image model routing")
            return []

    async def generate_response(self, messages: list[dict[str, str]], fallback_text: str) -> str:
        chunks: list[str] = []
        async for chunk in self.stream_response(messages, fallback_text):
            chunks.append(chunk)
        return "".join(chunks).strip()

    async def complete_response(
        self,
        messages: list[dict[str, object]],
        fallback_text: str = "",
        *,
        model_key: str | None = None,
        max_completion_tokens: int | None = None,
        temperature: float = 0.2,
        use_fallback_providers: bool = True,
        strict_model: bool = False,
        input_topic: bool = False,
        reject_truncated: bool = False,
        raise_on_provider_failure: bool = False,
        require_topic_quota_policy: bool = False,
        before_dispatch: Callable[[], None] | None = None,
    ) -> str:
        selected_model_key = (model_key or "") if strict_model or input_topic else self.normalize_chat_model_key(model_key)
        if input_topic:
            providers = self._database_providers_for_model(selected_model_key, input_topic=True)
        elif strict_model:
            providers = self._database_providers_for_model(selected_model_key, strict_model=True)
        else:
            providers = self._providers_for_chat_model(selected_model_key)
        if not use_fallback_providers:
            providers = providers[:1]
        last_failure: Exception | None = None
        for provider in providers:
            if not provider.available or not provider.base_url or not provider.api_key:
                continue
            metric_labels = {"provider": provider.name, "model_key": provider.model_key or selected_model_key}
            try:
                if before_dispatch is not None:
                    before_dispatch()
                if input_topic:
                    allowed = (
                        self._allow_topic_provider_request(provider, require_policy=True)
                        if require_topic_quota_policy else self._allow_topic_provider_request(provider)
                    )
                    if not allowed:
                        chat_topic_provider_requests_total.labels(**metric_labels, result="quota_denied").inc()
                        continue
                    if before_dispatch is None:
                        chat_topic_provider_requests_total.labels(**metric_labels, result="attempted").inc()
                text = await self._complete_openai_compatible(
                    provider,
                    messages,
                    max_completion_tokens=max_completion_tokens,
                    temperature=temperature,
                    timeout_seconds=self.settings.llm_request_timeout_seconds,
                    client_kind="chat",
                    **({"topic_usage_labels": metric_labels} if input_topic else {}),
                    **({"reject_truncated": True} if reject_truncated else {}),
                    **({"before_dispatch": before_dispatch} if before_dispatch is not None else {}),
                )
                if input_topic:
                    chat_topic_provider_requests_total.labels(
                        **metric_labels, result="response" if text.strip() else "empty",
                    ).inc()
                if text.strip():
                    self._reset_provider(provider)
                    record_model(classifier_model=provider.model)
                    return text.strip()
                last_failure = None
                self._mark_provider_failure(provider)
            except asyncio.CancelledError:
                if input_topic:
                    chat_topic_provider_requests_total.labels(**metric_labels, result="cancelled").inc()
                raise
            except Exception as exc:
                if before_dispatch is not None and isinstance(exc, QuotaSettlementError):
                    raise
                if input_topic:
                    chat_topic_provider_requests_total.labels(**metric_labels, result="error").inc()
                    logger.warning("topic_provider_failed provider=%s model_key=%s error_type=%s",
                                   provider.name, selected_model_key, type(exc).__name__)
                    self._mark_provider_failure(provider)
                    continue
                if raise_on_provider_failure:
                    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                        last_failure = TimeoutError()
                    else:
                        last_failure = exc if isinstance(exc, LLMCallError) else _chat_provider_failure(
                            provider.name, http_status=self._http_status_code(exc),
                        )
                    self._mark_provider_failure(provider)
                    continue
                logger.warning(
                    "llm_completion_provider_failure provider=%s model=%s model_key=%s error_type=%s error=%s",
                    provider.name,
                    provider.model,
                    selected_model_key,
                    type(exc).__name__,
                    str(exc)[:300],
                )
                self._mark_provider_failure(provider)
        if last_failure is not None:
            raise last_failure from None
        return fallback_text.strip()

    def _allow_topic_provider_request(self, provider: ProviderState, *, require_policy: bool = False) -> bool:
        if provider.account_id is None:
            return not require_policy
        from backend.models.llm_model import LLMModelConfig
        from backend.services.llm_quota_service import llm_quota_service, valid_provider_request_limits

        with self._session_factory() as db:
            model = db.scalar(select(LLMModelConfig).where(
                LLMModelConfig.model_key == provider.model_key,
                LLMModelConfig.provider_account_id == provider.account_id,
                LLMModelConfig.provider_model == provider.model,
                LLMModelConfig.is_enabled.is_(True),
                LLMModelConfig.capability_text.is_(True),
            ))
            if model is None or (require_policy and not valid_provider_request_limits(model.quota_policy)):
                return False
            return llm_quota_service.allow_classifier_provider_request(model)

    async def stream_response(
        self,
        messages: list[dict[str, str]],
        fallback_text: str,
        *,
        model_key: str | None = None,
    ) -> AsyncIterator[str]:
        async with closing_llm_stream(self.stream_events(messages, fallback_text, model_key=model_key)) as stream:
            async for event in stream:
                if event.type == "chunk":
                    yield event.content

    async def stream_events(
        self,
        messages: list[dict[str, str]],
        fallback_text: str,
        *,
        model_key: str | None = None,
        max_completion_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        deep_reasoning: bool = False,
        strict_model: bool = False,
        report_incomplete: bool = False,
    ) -> AsyncIterator[LLMStreamEvent]:
        selected_model_key = (model_key or "") if strict_model else self.normalize_chat_model_key(model_key)
        providers = (
            self._database_providers_for_model(selected_model_key, strict_model=True) if strict_model
            else self._providers_for_chat_model(selected_model_key)
        )
        fallback_reason = "no_available_provider"
        terminal_error = (
            LLMCallError(code="selected_model_unavailable", rejected_before_output=True) if strict_model
            else LLMCallError()
        )
        all_attempts_rejected = True
        for index, provider in enumerate(providers):
            if not provider.available or not provider.base_url or not provider.api_key:
                continue
            if deep_reasoning and not self._interactive_text_options(provider, deep_reasoning=True):
                continue
            try:
                yielded_text = False
                pending_usage_events: list[LLMStreamEvent] = []
                stream_func = getattr(self._stream_openai_compatible, "__func__", None)
                if stream_func is not LLMService._stream_openai_compatible:
                    async with closing_llm_stream(self._stream_openai_compatible(provider, messages)) as stream:
                        async for chunk in stream:
                            if not chunk:
                                continue
                            yielded_text = True
                            yield LLMStreamEvent(
                                type="chunk",
                                content=chunk,
                                provider_name=provider.name,
                                provider_model=provider.model,
                                model_key=provider.model_key,
                                used_fallback=index > 0 or bool(provider.model_key and provider.model_key != selected_model_key),
                            )
                else:
                    async with closing_llm_stream(self._stream_openai_compatible_events(
                        provider,
                        messages,
                        max_completion_tokens=max_completion_tokens,
                        temperature=temperature,
                        top_p=top_p,
                        deep_reasoning=deep_reasoning,
                        **({"report_incomplete": True} if report_incomplete else {}),
                    )) as stream:
                        async for event in stream:
                            if event.type == "incomplete":
                                for usage_event in pending_usage_events:
                                    yield usage_event
                                yield event
                                return
                            if event.type == "reasoning_progress":
                                yield event
                                continue
                            if event.type == "usage":
                                if yielded_text:
                                    yield event
                                else:
                                    pending_usage_events.append(event)
                                continue
                            if not event.content:
                                continue
                            yielded_text = True
                            event.model_key = provider.model_key
                            event.used_fallback = index > 0 or bool(provider.model_key and provider.model_key != selected_model_key)
                            yield event
                            if pending_usage_events:
                                for usage_event in pending_usage_events:
                                    yield usage_event
                                pending_usage_events.clear()
                if yielded_text:
                    self._reset_provider(provider)
                    return
                fallback_reason = "empty_stream"
                all_attempts_rejected = False
                terminal_error = LLMCallError()
                llm_stream_provider_failure_total.labels(
                    provider=provider.name,
                    model_key=selected_model_key,
                    reason=fallback_reason,
                ).inc()
                logger.warning(
                    "llm_stream_provider_failure reason=%s provider=%s model=%s model_key=%s",
                    fallback_reason,
                    provider.name,
                    provider.model,
                    selected_model_key,
                )
                self._mark_provider_failure(provider)
                if strict_model:
                    break
            except Exception as exc:
                fallback_reason = "provider_exception"
                if isinstance(exc, LLMCallError):
                    terminal_error = exc
                elif isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
                    terminal_error = LLMCallError(
                        _CHAT_FAILURE_MESSAGES["upstream_connection_failed"], code="upstream_connection_failed"
                    )
                else:
                    terminal_error = _chat_provider_failure(provider.name, http_status=self._http_status_code(exc))
                if strict_model and (terminal_error.code == "upstream_quota" or terminal_error.http_status in {401, 403, 404}):
                    terminal_error = LLMCallError(
                        code="selected_model_unavailable", rejected_before_output=True,
                        http_status=terminal_error.http_status, business_code=terminal_error.business_code,
                    )
                all_attempts_rejected &= terminal_error.rejected_before_output and not yielded_text
                terminal_error.rejected_before_output = all_attempts_rejected
                llm_stream_provider_failure_total.labels(
                    provider=provider.name,
                    model_key=selected_model_key,
                    reason=fallback_reason,
                ).inc()
                logger.warning(
                    "llm_stream_provider_failure reason=%s provider=%s model=%s model_key=%s "
                    "error_type=%s category=%s http_status=%s business_code=%s",
                    fallback_reason,
                    provider.name,
                    provider.model,
                    selected_model_key,
                    type(exc).__name__,
                    terminal_error.code,
                    terminal_error.http_status,
                    terminal_error.business_code,
                )
                self._mark_provider_failure(provider)
                if yielded_text or (strict_model and not terminal_error.rejected_before_output):
                    # An unconfirmed attempt may already be generating or billing upstream.
                    if terminal_error is exc:
                        raise
                    raise terminal_error from exc

        logger.warning("llm_stream_failed reason=%s model_key=%s", fallback_reason, selected_model_key)
        raise terminal_error

    async def stream_exact_chat_events(
        self,
        messages: list[dict[str, str]],
        *,
        model: ExactChatModel,
        claim_dispatch: Callable[[], bool],
        deep_reasoning: bool = False,
        max_completion_tokens: int | None = None,
    ) -> AsyncIterator[LLMStreamEvent]:
        """Use the frozen account and model after the caller claims this one dispatch."""
        with self._session_factory() as session:
            from backend.models.llm_model import LLMModelConfig

            config = self._active_models_by_key(
                session, [model.model_key], LLMModelConfig.capability_text,
            ).get(model.model_key)
            if (
                config is None or config.provider_account is None
                or not config.provider_account.is_enabled or ExactChatModel.from_config(config) != model
                or not read_chat_assignments(session).allows_student_model(model.model_key)
            ):
                raise LLMCallError(code="selected_model_unavailable", rejected_before_output=True)
            provider = self._provider_for_config(config)
        if not provider.base_url or not provider.api_key or (
            deep_reasoning and not self._interactive_text_options(provider, deep_reasoning=True)
        ):
            raise LLMCallError(code="selected_model_unavailable", rejected_before_output=True)

        async with closing_llm_stream(self._stream_openai_compatible_events(
            provider, messages, deep_reasoning=deep_reasoning,
            max_completion_tokens=max_completion_tokens, claim_dispatch=claim_dispatch,
        )) as stream:
            async for event in stream:
                event.model_key = model.model_key
                yield event

    async def extract_image_text(
        self,
        *,
        image_bytes: bytes,
        mime_type: str,
        subject: str,
        model_key: str | None = None,
    ) -> str:
        prompt = (
            f"你现在执行高中{subject}题目图片的 OCR。"
            "只提取图片里能明确看清的文字、数字、公式、标签。"
            "不要解释，不要总结，不要补全看不清的内容。"
            "如果看不清，只输出能确认的部分。"
        )
        return await self._generate_image_completion(
            prompt=prompt,
            image_bytes=image_bytes,
            mime_type=mime_type,
            model_key=model_key,
        )

    async def summarize_academic_image(
        self,
        *,
        image_bytes: bytes,
        mime_type: str,
        subject: str,
        user_text: str,
        ocr_text: str,
        model_key: str | None = None,
        detail_image: tuple[bytes, str] | None = None,
        task_context: str = "",
        accept: Callable[[str], bool] | None = None,
    ) -> str:
        direct_image_instructions = (
            "直接看原图。逐项保留公式的上下标、正负号、分式、单位和不等号，"
            f"{DIRECT_IMAGE_SUBJECT_GUIDANCE[subject]}"
            "没有题干时只记录能确认的图示。"
            "仅在解题所需的符号、数值或图示确实看不清时，"
            "在 uncertainties 中指出对应位置和类型；不要补写公式或条件。"
            "题目要求求出的量、答题空格、无关手写批注或相邻题裁边都不属于当前题缺项。"
            "优先依据学生指定的题号、小问、选项或图中对象确定目标。"
            "detected_subject 仅在明确属于某一高中学科时填学科标准名，如数学、物理、语文、政治；不确定留空。"
            "同页有多题且目标无法唯一确定时，不要替学生选。"
            "学生明确问教材材料、表格或手绘图时，只要可见材料足够，就属于学科问题。"
            '直接读图还须输出 task_assessment 对象，包含 status、target、question_choices、missing_kind、focus_box 和 rotation。'
            'status 只用 ready（当前问可以依据清晰证据开始引导）、'
            'target_unclear（需确认想问哪题或哪个小问）、missing（缺当前问必要证据）。'
            'target 写明确目标题号或对象；不明确时留空。question_choices 只列清楚可见的阿拉伯数字题号。'
            '地理题若引用甲地、乙地等地点，必须有图、材料或学生文字说明该地点是什么。'
            '用 reference_evidence 对象记录地点标签到支持它的可见原句或地图标注的映射。'
            '“甲地岩溶发育程度低”之类的设问描述不能作为甲地位置证据。只有小问、失去材料时必须标 missing。'
            'missing_kind 仅可用 prompt、formula、value、scale、direction、diagram、answer 或空字符串。'
            'focus_box 是原始图上待核对区域的 [左,上,右,下]，各数在 0 到 1 之间；不能定位则为 null。'
            'rotation 是把图转正需要顺时针旋转的角度，只允许 0、90、180、270。'
            'ready 时 question_text 和其他识别字段只列能确认的题目内容及相关材料；'
            '如果确实有不能确认的必要条件，使用 missing，不得猜测公式、数字、方向。'
            '如果有第二张图，它是同一张原图的局部放大或方向校正，结合第一张完整图核对，不要当作另一道题。'
        ) if subject in DIRECT_IMAGE_SUBJECT_GUIDANCE else ""
        prompt = (
            f"你在辅助理解一张高中{subject}题目图片。"
            "请只输出 JSON 单对象，UTF-8，无 markdown 围栏。"
            "不要直接给最终答案，不要编造看不清的内容。"
            "JSON 字段必须包含："
            '"is_academic" (boolean), '
            '"subject_guess" (string), '
            '"question_text" (string), '
            '"known_conditions" (string array), '
            '"options" (object，键为 A/B/C/D 等选项号), '
            '"formulas_latex" (string array), '
            '"diagrams" (array of objects，每项含 type 和 description), '
            '"handwriting" (string), '
            '"printed_answer" (string，图中印刷的参考答案/解析，无则空), '
            '"uncertainties" (string array), '
            '"quality_issues" (array，只能使用 blur/dark/incomplete/glare)。'
            "如果图片不是高中学科题目，is_academic=false，其余字段尽量留空，并在 uncertainties 说明原因。"
            f"{direct_image_instructions}"
            f"学生补充文字：{user_text or '（无）'}。"
            f"OCR 提取：{ocr_text or '（无）'}。"
        )
        if task_context and subject in DIRECT_IMAGE_SUBJECT_GUIDANCE:
            prompt += (
                "以下是上一轮对话的一小段，只用于理解学生这次为何发图；"
                "不能把上轮内容当作图中已核实的条件，也不能自行选择新图中的题号。"
                f"上一轮：{task_context[:600]}"
            )
        return await self._generate_image_completion(
            prompt=prompt,
            image_bytes=image_bytes,
            mime_type=mime_type,
            model_key=model_key,
            accept=accept,
            **({"detail_image": detail_image} if detail_image else {}),
        )

    def _reset_provider(self, provider: ProviderState) -> None:
        provider.failures = 0
        provider.open_until = None

    def _mark_provider_failure(self, provider: ProviderState) -> None:
        provider.failures += 1
        if provider.failures >= self.settings.llm_circuit_breaker_threshold:
            provider.open_until = datetime.now(UTC) + timedelta(seconds=self.settings.llm_circuit_breaker_seconds)

    async def _stream_openai_compatible(self, provider: ProviderState, messages: list[dict[str, str]]):
        async with closing_llm_stream(self._stream_openai_compatible_events(provider, messages)) as stream:
            async for event in stream:
                if event.type == "chunk":
                    yield event.content

    async def _stream_openai_compatible_events(
        self,
        provider: ProviderState,
        messages: list[dict[str, str]],
        *,
        max_completion_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        deep_reasoning: bool = False,
        claim_dispatch: Callable[[], bool] | None = None,
        report_incomplete: bool = False,
    ) -> AsyncIterator[LLMStreamEvent]:
        content_filter = ThinkingContentFilter()
        emitted_text = ""
        headers = {"Authorization": f"Bearer {provider.api_key}", "Content-Type": "application/json"}
        payload = {
            "model": provider.model,
            "messages": messages,
            "temperature": temperature if temperature is not None else 0.3,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if top_p is not None:
            payload["top_p"] = top_p
        if max_completion_tokens:
            payload["max_completion_tokens"] = max_completion_tokens
        payload.update(self._interactive_text_options(provider, deep_reasoning=deep_reasoning))
        url = self._chat_completions_url(provider.base_url)
        raw_event_count = 0
        content_event_count = 0
        reasoning_event_count = 0
        usage_event_count = 0
        finish_reasons: list[str] = []
        saw_done = False
        client = await self._get_chat_http_client()
        request_options = {}
        if claim_dispatch is not None:
            request_options["follow_redirects"] = False
            if not claim_dispatch():
                raise LLMCallError(code="model_call_failed", rejected_before_output=True)
        async with client.stream("POST", url, headers=headers, json=payload, **request_options) as response:
            try:
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    http_status = exc.response.status_code
                    if http_status != 429 and not (provider.name.lower() == "minimax" and http_status in {400, 402}):
                        raise
                    body = bytearray()
                    try:
                        async for part in response.aiter_bytes(chunk_size=4096):
                            body.extend(part)
                            if len(body) > 16_384:
                                break
                    except httpx.RequestError:
                        body.clear()
                    try:
                        error_payload = json.loads(body)
                    except (ValueError, UnicodeDecodeError):
                        error_payload = None
                    raise _chat_provider_failure(
                        provider.name, http_status=http_status,
                        payload=error_payload if isinstance(error_payload, dict) else None,
                    ) from exc
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        saw_done = True
                        break
                    payload = json.loads(data)
                    raw_event_count += 1
                    base_resp = payload.get("base_resp")
                    if payload.get("error") or (
                        isinstance(base_resp, dict) and str(base_resp.get("status_code", "0")) != "0"
                    ):
                        error = _chat_provider_failure(provider.name, payload=payload)
                        if content_event_count or reasoning_event_count or usage_event_count:
                            error.rejected_before_output = False
                        raise error
                    usage = self._parse_usage(payload)
                    if usage is not None:
                        usage_event_count += 1
                        yield LLMStreamEvent(
                            type="usage",
                            usage=usage,
                            provider_name=provider.name,
                            provider_model=provider.model,
                        )
                        # Controlled streams may put the final content delta and usage in one frame.
                        if claim_dispatch is None:
                            continue
                    choice = (payload.get("choices") or [{}])[0]
                    finish_reason = choice.get("finish_reason")
                    if finish_reason:
                        finish_reasons.append(str(finish_reason))
                    delta = _content_text(choice.get("delta", {}).get("content"))
                    message_content = _content_text(choice.get("message", {}).get("content"))
                    reasoning_content = _content_text(choice.get("delta", {}).get("reasoning")) or _content_text(
                        choice.get("delta", {}).get("reasoning_content")
                    )
                    if reasoning_content:
                        reasoning_event_count += 1
                        if deep_reasoning and (reasoning_event_count == 1 or reasoning_event_count % 20 == 0):
                            # Report activity only; internal reasoning may contain
                            # answers or unsafe material and never reaches the SSE.
                            yield LLMStreamEvent(type="reasoning_progress", content="正在深入分析题目，回复准备好后会继续引导你。")
                    text = delta or message_content
                    if text and emitted_text and text.startswith(emitted_text):
                        text = text[len(emitted_text) :]
                    if text:
                        content_event_count += 1
                        visible_text = content_filter.feed(text)
                        if visible_text:
                            emitted_text += visible_text
                            yield LLMStreamEvent(
                                type="chunk",
                                content=visible_text,
                                provider_name=provider.name,
                                provider_model=provider.model,
                            )
            finally:
                # Close before httpx marks the response closed: a cancelled
                # disconnect scope must not interrupt the actual socket release.
                with CancelScope(shield=True):
                    await response.aclose()

        if content_event_count and not (saw_done or finish_reasons):
            raise LLMCallError(
                _CHAT_FAILURE_MESSAGES["upstream_connection_failed"], code="upstream_connection_failed"
            )
        if claim_dispatch is not None and _incomplete_output(finish_reasons):
            yield LLMStreamEvent(type="incomplete")
            return
        final_visible_text = content_filter.flush()
        if final_visible_text:
            emitted_text += final_visible_text
            yield LLMStreamEvent(
                type="chunk",
                content=final_visible_text,
                provider_name=provider.name,
                provider_model=provider.model,
            )
        if report_incomplete and _incomplete_output(finish_reasons):
            yield LLMStreamEvent(type="incomplete", provider_name=provider.name,
                                 provider_model=provider.model, model_key=provider.model_key)
            return
        if not emitted_text:
            logger.warning(
                "llm_stream_no_visible_content provider=%s model=%s raw_events=%s content_events=%s reasoning_events=%s usage_events=%s finish_reasons=%s",
                provider.name,
                provider.model,
                raw_event_count,
                content_event_count,
                reasoning_event_count,
                usage_event_count,
                ",".join(finish_reasons),
            )

    @staticmethod
    def _parse_usage(payload: dict) -> LLMUsage | None:
        raw_usage = payload.get("usage")
        if not isinstance(raw_usage, dict):
            return None
        completion_details = raw_usage.get("completion_tokens_details")
        prompt_details = raw_usage.get("prompt_tokens_details")
        return LLMUsage(
            prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
            completion_tokens=int(raw_usage.get("completion_tokens") or 0),
            total_tokens=int(raw_usage.get("total_tokens") or 0),
            reasoning_tokens=int(
                raw_usage.get("reasoning_tokens")
                or (completion_details.get("reasoning_tokens") if isinstance(completion_details, dict) else 0)
                or 0
            ),
            prompt_cache_hit_tokens=int(
                raw_usage.get("prompt_cache_hit_tokens")
                or (prompt_details.get("cached_tokens") if isinstance(prompt_details, dict) else 0)
                or 0
            ),
            prompt_cache_miss_tokens=int(raw_usage.get("prompt_cache_miss_tokens") or 0),
        )

    async def _generate_image_completion(
        self,
        *,
        prompt: str,
        image_bytes: bytes,
        mime_type: str,
        model_key: str | None = None,
        detail_image: tuple[bytes, str] | None = None,
        accept: Callable[[str], bool] | None = None,
    ) -> str:
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": self._image_data_url(image_bytes=image_bytes, mime_type=mime_type)},
                    },
                ],
            }
        ]
        if detail_image is not None:
            detail_bytes, detail_mime = detail_image
            messages[0]["content"].append({
                "type": "image_url",
                "image_url": {"url": self._image_data_url(image_bytes=detail_bytes, mime_type=detail_mime)},
            })
        for provider in self._image_completion_providers(model_key):
            if not provider.available or not provider.base_url or not provider.api_key:
                continue
            try:
                started_at = monotonic()
                text = await self._complete_openai_compatible(provider, messages)
                if (
                    text.strip() and not self._looks_like_no_image_received(text)
                    and (accept is None or accept(text))
                ):
                    self._reset_provider(provider)
                    record_model(image_model=provider.model)
                    return text.strip()
            except Exception as exc:
                duration_seconds = monotonic() - started_at
                reason = self._image_call_failure_reason(exc)
                chat_image_vision_call_failures_total.labels(reason=reason).inc()
                logger.warning(
                    "chat_image_vision_call_failure provider=%s model=%s error_type=%s http_status=%s duration_seconds=%.3f",
                    provider.name,
                    provider.model,
                    type(exc).__name__,
                    self._http_status_code(exc),
                    duration_seconds,
                )
                self._mark_provider_failure(provider)
        return ""

    def _image_completion_providers(self, model_key: str | None) -> list[ProviderState]:
        return self._database_image_provider_for_model(model_key)

    @staticmethod
    def _looks_like_no_image_received(text: str) -> bool:
        normalized = re.sub(r"\s+", "", (text or "").strip())
        return bool(normalized) and any(pattern.search(normalized) for pattern in NO_IMAGE_RECEIVED_PATTERNS)

    @staticmethod
    def _http_status_code(exc: Exception) -> int | None:
        if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
            return exc.response.status_code
        return None

    @classmethod
    def _image_call_failure_reason(cls, exc: Exception) -> str:
        status_code = cls._http_status_code(exc)
        if status_code is not None:
            if 400 <= status_code < 500:
                return "http_4xx"
            if status_code >= 500:
                return "http_5xx"
            return "other"
        if isinstance(exc, httpx.TimeoutException):
            return "timeout"
        if isinstance(exc, httpx.RequestError):
            return "network"
        return "other"

    async def _complete_openai_compatible(
        self,
        provider: ProviderState,
        messages: list[dict[str, object]],
        *,
        max_completion_tokens: int | None = None,
        temperature: float = 0.1,
        timeout_seconds: float | None = None,
        client_kind: Literal["chat", "vision"] = "vision",
        topic_usage_labels: dict[str, str] | None = None,
        reject_truncated: bool = False,
        before_dispatch: Callable[[], None] | None = None,
    ) -> str:
        headers = {"Authorization": f"Bearer {provider.api_key}", "Content-Type": "application/json"}
        payload = {
            "model": provider.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if max_completion_tokens:
            payload["max_completion_tokens"] = max_completion_tokens
        options = self._interactive_text_options(provider)
        if "enable_thinking" in options or client_kind == "chat" or provider.model.lower() == "minimax-m3.1-flash":
            payload.update(options)
        url = self._chat_completions_url(provider.base_url)
        timeout = httpx.Timeout(timeout_seconds or self.settings.effective_chat_image_vision_timeout_seconds)
        client = (
            await self._get_chat_http_client()
            if client_kind == "chat"
            else await self._get_vision_http_client()
        )
        request_options = {}
        if before_dispatch is not None:
            before_dispatch()
            request_options["follow_redirects"] = False
            if topic_usage_labels is not None:
                chat_topic_provider_requests_total.labels(**topic_usage_labels, result="attempted").inc()
        response = await client.post(url, headers=headers, json=payload, timeout=timeout, **request_options)
        response.raise_for_status()
        body = response.json()
        if topic_usage_labels is not None:
            try:
                usage = self._parse_usage(body)
            except (TypeError, ValueError):
                usage = None
            if usage is not None:
                for kind in ("prompt", "completion", "reasoning"):
                    chat_topic_provider_tokens_total.labels(**topic_usage_labels, kind=kind).inc(
                        max(0, getattr(usage, f"{kind}_tokens")),
                    )
            else:
                chat_topic_provider_requests_total.labels(**topic_usage_labels, result="usage_missing").inc()
        choice = body.get("choices", [{}])[0]
        if reject_truncated and _incomplete_output([choice.get("finish_reason")]):
            return ""
        message = choice.get("message", {})
        return _content_text(message.get("content", ""))

    @staticmethod
    def _interactive_text_options(provider: ProviderState, *, deep_reasoning: bool = False) -> dict:
        return LLMService._model_reasoning_options(
            provider.name, provider.base_url, provider.model, deep_reasoning=deep_reasoning,
        )

    @staticmethod
    def _model_reasoning_options(provider_name: str, base_url: str | None, model: str, *, deep_reasoning: bool) -> dict:
        if (
            provider_name.casefold() == "esm" and model in {"qwen/qwen3.7-plus/v2", "qwen/qwen3.8-flash"}
            and LLMService._chat_completions_url(base_url or "") == "https://model-router.edu-aliyun.com/v1/chat/completions"
        ):
            return {"enable_thinking": deep_reasoning}
        # These deployed models otherwise spend the short answer budget on
        # hidden reasoning before giving the student any visible guidance.
        if provider_name.casefold() == "minimax" and model.lower() == "minimax-m3.1-flash":
            return {"reasoning_effort": "high" if deep_reasoning else "low"}
        if model.lower() == "deepseek-v4-flash" or (
            provider_name == "302ai" and model.lower() == "glm-5.3-flash"
        ):
            return {"thinking": {"type": "enabled" if deep_reasoning else "disabled"}}
        if model.lower() == "glm-4.5-flash":
            # 智谱 GLM-4.5-Flash：混合推理，thinking.type enabled/disabled；
            # 官方 2026-01-30 下线后自动路由 GLM-4.7-Flash（同样支持该参数）
            return {"thinking": {"type": "enabled" if deep_reasoning else "disabled"}}
        return {}

    @staticmethod
    def _chat_completions_url(base_url: str) -> str:
        normalized = base_url.rstrip("/")
        if normalized.endswith("/chat/completions"):
            return normalized
        if normalized.endswith("/v1"):
            return f"{normalized}/chat/completions"
        return f"{normalized}/v1/chat/completions"

    @staticmethod
    def _image_data_url(*, image_bytes: bytes, mime_type: str) -> str:
        return f"data:{mime_type};base64,{b64encode(image_bytes).decode('ascii')}"


llm_service = LLMService()
