from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from hashlib import file_digest, sha256
from io import BytesIO
import json
import logging
import mimetypes
import re
from threading import BoundedSemaphore
from time import perf_counter
from typing import Annotated, Any

from anyio import CancelScope
from fastapi import APIRouter, Body, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import Discriminator, Tag, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.config import get_settings
from backend.database import SessionLocal, db_pool_scope
from backend.dependencies import CurrentStudent, CurrentUser, DbSession
from backend.models.teach_back import TeachBackState, TeachBackTurn
from backend.services import teach_back_service as teach_back
from backend.services import teach_back_stream
from backend.services.math_step_check import confirms_intermediate_step, math_step_evidence
from backend.services.chat_permission_service import ensure_chat_allowed
from backend.models.agent_config import AgentConfig
from backend.models.chat_request_attempt import ChatRequestAttempt
from backend.models.conversation import (
    ChatMessageAttachment,
    Conversation,
    GuidanceStage,
    IMAGE_ONLY_MESSAGE_PLACEHOLDER,
    Message,
    MessageRole,
    normalize_conversation_seed,
    summarize_conversation_topic,
)
from backend.models.llm_account import LLMProviderAccount
from backend.models.llm_model import LLMModelConfig, QuotaBillingMode
from backend.models.llm_usage import LLMUsageEvent
from backend.models.knowledge import DocumentStatus, KnowledgeChunk, KnowledgeDocument, ResourceType
from backend.models.incentive import StudentIncentiveEvent
from backend.models.schemas import (
    ChatModelOptionRead,
    ChatModelQuotaRead,
    ChatModelStatusRead,
    ChatSubjectOptionRead,
    ChatRequest,
    ChatRetryCheck,
    TeachBackExit,
    TeachBackRetryCheck,
    TeachBackSend,
    TeachBackStart,
    TeachBackSummary,
    ConversationRead,
    ConversationSummaryRead,
    PinConversationRequest,
    ArchiveConversationRequest,
    QuestionRecommendationRead,
    QuestionRecommendationRequest,
    ResolveConversationRequest,
)
from backend.models.agent_role import AgentRole
from backend.models.user import User, UserRole
from backend.services.audit_service import audit_service
from backend.services.agent_role_service import (
    ResolvedRoleSnapshot,
    agent_role_service,
    role_input_bypassed,
    snapshot_from_persisted_message,
    snapshot_from_replay,
    unsafe_role_output,
)
from backend.services.chat_attachment_service import StoredChatAttachment, chat_attachment_service
from backend.services.chat_image_understanding_service import ImageUnderstandingResult, chat_image_understanding_service
from backend.services.topic_guard import GuardContext, LINK, MEDICAL, REFUSALS
from backend.services.topic_decision_audit import (
    bind_topic_message, capture_topic_context, finish_topic_audit, log_topic_decision,
    observe_topic_frame, record_topic_output, start_topic_audit,
)
from backend.services.first_refusal_audit import _redacted_question, log_first_refusal, record_model, trace_first_question
from backend.services.filter_service import AMBIGUOUS_NUMERIC_RULES, FilterDecision, OutputValidation, filter_service
from backend.services.llm_quota_service import QuotaDenied, QuotaReservation, QuotaSettlementError, llm_quota_service
from backend.services.chat_routing_service import read_chat_assignments
from backend.services.llm_service import LLMCallError, MATH_FOLLOWUP_REPAIR_CODE, MODEL_CALL_FAILED_MESSAGE, LeadingModeTagParser, LLMService, LLMStreamEvent, LLMUsage, chat_model_menu_query, closing_llm_stream, llm_service
from backend.services.reply_quality import REPLY_QUALITY_ISSUES, reply_quality_issue, split_pending_reply_tail
from backend.services.metrics_service import (
    chat_background_ready_wait_seconds,
    chat_body_completed_seconds,
    chat_history_load_seconds,
    chat_output_validation_seconds,
    chat_rag_session_cache_total,
    chat_fact_mode_total,
    chat_first_token_seconds,
    chat_full_response_seconds,
    chat_image_understanding_seconds,
    chat_intent_classify_seconds,
    chat_practice_review_total,
    chat_queue_wait_seconds,
    chat_rag_retrieval_seconds,
    chat_role_request_total,
    chat_topic_classify_total,
    chat_role_resolution_seconds,
    chat_request_total,
    chat_suggested_replies_seconds,
    chat_stream_disconnect_total,
    chat_stream_safety_rewrite_total,
    filter_blocked_total,
    guidance_stage_total,
    llm_queue_depth,
    sse_active_connections,
)
from backend.services.question_cache_service import QuestionCacheLookup, question_cache_service
from backend.services.question_profile_collector import question_profile_collector
from backend.services.queue_service import QueueFullError, queue_service
from backend.services.rag_service import RetrievalResult, rag_service
from backend.services.request_replay_service import request_replay_service
from backend.services.background_chat_service import background_chat_service
from backend.services.physics_error_profile_service import physics_error_profile_service
from backend.services.physics_guidance_service import physics_guidance_service
from backend.services.socratic_service import socratic_service
from backend.services import integration_service as link, integration_receipts
from backend.models.integration import execute as integration_sql
from backend.services.integration_protocol import Fault as IntegrationFault
from backend.services.subject_guidance_service import SUBJECT_STRATEGY_RULES, SubjectTeachingMode, subject_guidance_service
from backend.services.intent_classify_service import intent_classify_service
from backend.services.incentive_service import QualitySignalFilter, incentive_service
from backend.services.subject_profile_service import subject_profile_service
from backend.services.suggested_reply_service import suggested_reply_service
from backend.services.store_service import BaseStore, store
from backend.services.subject_availability_service import SUBJECT_DISABLED_MESSAGE, get_enabled_subjects
from backend.subjects import DIRECT_IMAGE_SUBJECT_GUIDANCE, is_valid_subject
from backend.time_utils import assume_utc, now_utc

from backend.services.conversation_context import image_context_record, stored_image_context

router = APIRouter(prefix="/api/chat", tags=["chat"])
logger = logging.getLogger(__name__)
UNSETTLED_DELIVERY_STATUS = "unsettled"
QUOTA_SETTLEMENT_CODE = "quota_settlement_unconfirmed"
QUOTA_SETTLEMENT_MESSAGE = "回答已保存，额度结算未确认。请在学习记录中查看。"
MAX_ACTIVE_CONVERSATIONS = 10
BLOCKED_DELIVERY_STATUS = "blocked"


def _active_conversation_count(db: DbSession, student_id: int) -> int:
    return db.scalar(
        select(func.count(Conversation.id)).where(
            Conversation.student_id == student_id,
            Conversation.deleted_by_student_at.is_(None),
            Conversation.is_archived.is_(False),
        )
    ) or 0


def _ensure_active_conversation_capacity(db: DbSession, student_id: int, *, action: str) -> None:
    """名额满了直接拒绝并说明怎么做；不替学生自动归档任何对话——留哪些由学生自己决定。"""
    # PostgreSQL 串行化同一学生的新建/恢复；SQLite 由单写事务提供等价约束。
    db.scalar(select(User.id).where(User.id == student_id).with_for_update())
    active_count = _active_conversation_count(db, student_id)
    if active_count < MAX_ACTIVE_CONVERSATIONS:
        return
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "conversation_capacity_exhausted",
            "message": (
                f"未归档对话已达上限 {MAX_ACTIVE_CONVERSATIONS} 个，"
                f"请先在学习记录里归档或删除一个旧对话，再{action}。"
            ),
            "count": active_count,
            "limit": MAX_ACTIVE_CONVERSATIONS,
        },
    )

STREAM_HEARTBEAT_SECONDS = 15
STREAM_FORCE_FLUSH_CHARS = 96
STREAM_GUARD_TAIL_CHARS = 24
STREAM_BOUNDARY_CHARS = {"。", "！", "？", "!", "?", "；", ";", "\n"}
SUGGESTED_REPLIES_TIMEOUT_SECONDS = 2.0
AGENT_CONFIG_CACHE_TTL_SECONDS = 60.0
RAG_SESSION_CACHE_TTL_SECONDS = 600
_active_agent_config_cache: tuple[AgentConfig | None, float, int | None] = (None, 0.0, None)
rag_session_store: BaseStore = store
ANSWER_SUBMISSION_RE = re.compile(r"[A-Da-d]|\d|[=≈]|^是|^不是|^对|^错|^能|^不能|^正确|^不正确")
ANSWER_REQUEST_RE = re.compile(r"直接(告诉|给|说)|答案是什么|是多少|不会|不知道|怎么做")
SHORT_FOLLOWUP_BLOCK_RE = re.compile(r"怎么|为什么|什么是|讲|解释|求|计算|证明|答案|不会|不知道|直接|再来|出一道|推荐")
CONTEXTUAL_QUICK_REPLY_RE = re.compile(
    r"(?:对|不对|是|不是|能|不能|可以|不可以|会|不会|没有|不知道|"
    r"(?:我)?(?:还)?(?:不懂|没懂|没看懂)|(?:选)?[a-d])[。.!！]?"
)
ORDINAL_TOPIC_REPLY_RE = re.compile(r"第[一二三四五六七八九十1-9]+(?:个|条|种|项)?(名词|代词|句子|选项|段落|单词|步骤)")
TOPIC_QUESTION_CHOICE_RE = re.compile(r"(?:哪个|哪条|哪种|哪项|哪一(?:个|条|种|项|段|步)?)(名词|代词|句子|选项|段落|单词|步骤)")
TOPIC_VERIFIED_TTL_SECONDS = 6 * 3600
SHORT_FOLLOWUP_PROMPT_MARKERS = ("？", "?", "请你", "你先", "试着", "能不能", "能否", "哪些", "什么条件", "是否", "吗")
QUESTION_RESOURCE_TYPES = {ResourceType.EXERCISE.value, ResourceType.QUESTION_SET.value}


def _looks_like_answer_submission(text: str) -> bool:
    stripped = text.strip()
    if not stripped or len(stripped) > 200:
        return False
    if ANSWER_REQUEST_RE.search(stripped):
        return False
    return bool(ANSWER_SUBMISSION_RE.search(stripped))


def _clip_followup_context(text: str, limit: int) -> str:
    normalized = re.sub(r"\s+", " ", (text or "").strip())
    if len(normalized) <= limit:
        return normalized
    return normalized[:limit].rstrip()


def _previous_user_topic(history_pairs: list[tuple[str, str]]) -> str:
    users = [content.strip() for role, content in history_pairs if role == MessageRole.USER.value and content.strip()]
    return next((content for content in reversed(users) if len(content) >= 30), users[0] if users else "")


async def _historical_image_context(
    db: DbSession, conversation: Conversation, before_turn: int, request: Request, model_key: str,
    *, recover_missing: bool = True, first_turn: int = 0,
) -> str:
    previous = [message for message in conversation.messages
                if message.role == MessageRole.USER and message.delivery_status == "completed"
                and first_turn <= message.turn_index < before_turn and message.attachment]
    if not previous:
        return ""
    selected = [previous[0]]
    if previous[-1].id != previous[0].id:
        selected.append(previous[-1])
    contexts = []
    for message in selected:
        attachment = message.attachment
        saved = stored_image_context(attachment.understanding_json)
        # Backfill the latest legacy attachment once; older originals stay labelled unavailable.
        if recover_missing and not saved and message.id == previous[-1].id and attachment.ocr_status not in {"failed", "off_topic"}:
            try:
                path = chat_attachment_service.resolve_path(attachment.storage_key)
                result = await _await_image_understanding(
                    request, image_bytes=path.read_bytes(), mime_type=attachment.mime_type,
                    subject=conversation.subject, user_text=message.content, model_key=model_key,
                    image_path=str(path), attachment_id=attachment.id,
                )
                if result.source not in {"failed", "off_topic"} and result.prompt_summary:
                    attachment.understanding_json = image_context_record(result)
                    db.add(attachment)
                    db.commit()
                    saved = stored_image_context(attachment.understanding_json)
            except HTTPException as exc:
                if exc.status_code == 499:
                    raise
                db.rollback()
                logger.warning("Historical image context unavailable for attachment %s", attachment.id)
            except Exception:
                db.rollback()
                logger.warning("Historical image context unavailable for attachment %s", attachment.id)
        contexts.append({"turn": message.turn_index, "识别材料": saved or "暂无可用识别材料，请勿假装看过原图"})
    return json.dumps(contexts, ensure_ascii=False)


def _previous_assistant_prompt(history_pairs: list[tuple[str, str]]) -> str:
    if not history_pairs or history_pairs[-1][0] != MessageRole.ASSISTANT.value:
        return ""
    prompt = history_pairs[-1][1].strip()
    if not prompt:
        return ""
    if not any(marker in prompt for marker in SHORT_FOLLOWUP_PROMPT_MARKERS):
        return ""
    return prompt


def _looks_like_short_followup_answer(text: str) -> bool:
    stripped = re.sub(r"\s+", "", (text or "").strip())
    if not stripped or len(stripped) > 24:
        return False
    if "?" in stripped or "？" in stripped:
        return False
    return not SHORT_FOLLOWUP_BLOCK_RE.search(stripped)


def _short_followup_context(
    *,
    subject: str,
    current_answer: str,
    history_pairs: list[tuple[str, str]],
) -> dict[str, str] | None:
    answer = (current_answer or "").strip()
    previous_prompt = _previous_assistant_prompt(history_pairs)
    if not previous_prompt or not _looks_like_short_followup_answer(answer):
        return None

    topic = _previous_user_topic(history_pairs)
    clipped_answer = _clip_followup_context(answer, 80)
    retrieval_query = " ".join(
        part
        for part in (
            _clip_followup_context(topic, 120),
            _clip_followup_context(previous_prompt, 180),
            clipped_answer,
        )
        if part
    )
    return {"retrieval_query": retrieval_query or clipped_answer}


def _chat_model_key_or_422(model_key: str | None) -> str:
    try:
        return llm_service.normalize_chat_model_key(model_key)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


def _stream_llm_response(messages: list[dict[str, str]], fallback_text: str, *, model_key: str):
    try:
        return llm_service.stream_response(messages, fallback_text, model_key=model_key)
    except TypeError as exc:
        if "model_key" not in str(exc):
            raise
        return llm_service.stream_response(messages, fallback_text)


async def _stream_llm_events(
    messages: list[dict[str, str]],
    fallback_text: str,
    *,
    model_key: str,
    max_completion_tokens: int | None = None,
    temperature: float | None = None,
    top_p: float | None = None,
    deep_reasoning: bool = False,
    strict_model: bool = False,
    report_incomplete: bool = False,
):
    stream_response_func = getattr(llm_service.stream_response, "__func__", None)
    if not strict_model and stream_response_func is not LLMService.stream_response:
        async with closing_llm_stream(_stream_llm_response(messages, fallback_text, model_key=model_key)) as stream:
            async for chunk in stream:
                yield LLMStreamEvent(type="chunk", content=chunk)
        return
    async with closing_llm_stream(llm_service.stream_events(
        messages,
        fallback_text,
        model_key=model_key,
        max_completion_tokens=max_completion_tokens,
        temperature=temperature,
        top_p=top_p,
        deep_reasoning=deep_reasoning,
        strict_model=strict_model,
        **({"report_incomplete": True} if report_incomplete else {}),
    )) as stream:
        async for event in stream:
            yield event


def _subject_llm_params(guidance_params: dict | None, subject: str) -> dict[str, float | int]:
    """从 guidance_params（含 by_subject 分学科覆盖）提取合法的 LLM 采样参数。

    非法值（类型错/越界）忽略并告警，回落默认——配置错误不可击穿聊天链路。
    """
    effective = socratic_service._effective_guidance_params(guidance_params, subject)
    raw = effective.get("llm_params")
    result: dict[str, float | int] = {}
    if not isinstance(raw, dict):
        return result
    temperature = raw.get("temperature")
    if isinstance(temperature, (int, float)) and not isinstance(temperature, bool) and 0.0 <= float(temperature) <= 1.5:
        result["temperature"] = float(temperature)
    elif temperature is not None:
        logger.warning("忽略非法 llm_params.temperature=%r (subject=%s)", temperature, subject)
    top_p = raw.get("top_p")
    if isinstance(top_p, (int, float)) and not isinstance(top_p, bool) and 0.0 < float(top_p) <= 1.0:
        result["top_p"] = float(top_p)
    elif top_p is not None:
        logger.warning("忽略非法 llm_params.top_p=%r (subject=%s)", top_p, subject)
    max_tokens = raw.get("max_tokens")
    if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0:
        result["max_tokens"] = max_tokens
    elif max_tokens is not None:
        logger.warning("忽略非法 llm_params.max_tokens=%r (subject=%s)", max_tokens, subject)
    return result


async def _classify_subject_mode(
    *,
    guidance_params: dict | None,
    question: str,
    subject: str,
    history_pairs: list[tuple[str, str]],
    has_image_turn: bool,
    practice_review_turn: bool,
    model_key: str | None,
    strict_model: bool = False,
) -> SubjectTeachingMode | None:
    """混合式意图识别：规则快路径 + 低置信时 LLM 分类兜底。

    仅在全部满足时才调用 LLM（默认关闭，配置灰度）：
    1. guidance_params.intent_classifier.enabled 为 True；
    2. 学科在注册表内且非物理（物理走深度专项服务）、命中可选学科白名单；
    3. 规则结果命中末位兜底规则（matched_by_trigger=False，低置信）；
    4. 非图片轮、非练习判卷轮。
    分类失败/超时/非法输出一律返回 None（fail-open 回纯规则）。
    """
    intent_cfg = (guidance_params or {}).get("intent_classifier")
    if not isinstance(intent_cfg, dict) or intent_cfg.get("enabled") is not True:
        return None
    if has_image_turn or practice_review_turn:
        return None
    if subject == "物理" or subject not in SUBJECT_STRATEGY_RULES:
        return None
    allowed_subjects = intent_cfg.get("subjects")
    if isinstance(allowed_subjects, list) and subject not in allowed_subjects:
        return None
    stage_estimate = socratic_service.infer_stage(len(history_pairs) // 2, guidance_params, subject)
    rule_result = subject_guidance_service.analyze(question, subject, stage_estimate)
    if rule_result is None or rule_result.matched_by_trigger:
        return None
    return await intent_classify_service.classify(
        question=question,
        subject=subject,
        model_key=model_key,
        timeout_seconds=intent_cfg.get("timeout_seconds"),
        **({"strict_model": True} if strict_model else {}),
    )


def _sse_event(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _split_stream_buffer(buffer: str, *, force: bool = False) -> tuple[list[str], str]:
    if not buffer:
        return [], ""

    segments: list[str] = []
    start = 0
    last_boundary = -1
    for index, char in enumerate(buffer):
        if char in STREAM_BOUNDARY_CHARS:
            segment = buffer[start : index + 1]
            if segment:
                segments.append(segment)
            start = index + 1
            last_boundary = index

    remainder = buffer[last_boundary + 1 :] if last_boundary >= 0 else buffer
    if force:
        if remainder:
            segments.append(remainder)
        return segments, ""

    if len(remainder) > STREAM_FORCE_FLUSH_CHARS:
        flush_upto = len(remainder) - STREAM_GUARD_TAIL_CHARS
        if flush_upto > 0:
            segments.append(remainder[:flush_upto])
            remainder = remainder[flush_upto:]

    return [segment for segment in segments if segment], remainder


def _compose_safe_rewrite(existing_text: str, rewrite_text: str) -> str:
    cleaned_existing = existing_text.rstrip()
    cleaned_rewrite = rewrite_text.strip()
    if not cleaned_existing or not cleaned_rewrite:
        return existing_text + cleaned_rewrite
    separator = "" if cleaned_existing.endswith(("。", "！", "？", "!", "?")) or existing_text.endswith("\n\n") else "\n\n"
    # SSE has already exposed existing_text verbatim, including trailing whitespace.
    return f"{existing_text}{separator}{cleaned_rewrite}"


class LearningSummaryParser:
    """Separate a short, explicitly public explanation from reply text.

    This only parses visible model content, never internal reasoning_content.
    Hold the summary until it can be safety-checked as a whole.
    """
    OPEN = "<learning_summary>"
    CLOSE = "</learning_summary>"

    def __init__(self) -> None:
        self.buffer = ""
        self.resolved = False
        self.discarding = False

    def feed(self, text: str) -> tuple[str | None, str]:
        if self.resolved:
            return None, text
        self.buffer += text
        trimmed = self.buffer.lstrip()
        if self.OPEN.startswith(trimmed):
            return None, ""
        if not trimmed.startswith(self.OPEN):
            self.resolved = True
            result, self.buffer = self.buffer, ""
            return None, result
        end = trimmed.find(self.CLOSE)
        if end < 0:
            if len(trimmed) > 4096:
                self.discarding = True
                self.buffer = self.OPEN + trimmed[-len(self.CLOSE):]
            return None, ""
        summary = trimmed[len(self.OPEN):end].strip()
        body = trimmed[end + len(self.CLOSE):]
        self.buffer = ""
        self.resolved = True
        return summary if not self.discarding and len(summary) <= 600 else None, body

    def flush(self) -> str:
        # An incomplete tagged summary never becomes an unvalidated reply.
        if self.buffer.lstrip().startswith(self.OPEN) or self.OPEN.startswith(self.buffer.lstrip()):
            return ""
        result, self.buffer = self.buffer, ""
        return result


_ROLE_SUMMARY_TAG = re.compile(r"<(/?)learning_summary\b[^>]*>", re.I)
_ROLE_ANSWER_BUFFER_LIMIT = 12_000


def _strip_role_summaries(text: str) -> str:
    parts = []
    start = depth = 0
    for tag in _ROLE_SUMMARY_TAG.finditer(text):
        closing = bool(tag[1])
        if not depth and not closing:
            parts.append(text[start:tag.start()])
        depth = max(0, depth - 1) if closing else depth + 1
        start = tag.end()
    if not depth:
        parts.append(text[start:])
    return "".join(parts).strip()


def _message_load_option():
    return selectinload(Conversation.messages).selectinload(Message.attachment)


def _history_message_load_option():
    return selectinload(Conversation.messages).joinedload(Message.attachment).load_only(
        ChatMessageAttachment.original_filename,
        ChatMessageAttachment.mime_type,
        ChatMessageAttachment.ocr_status,
    )


def _student_conversation_read(conversation: Conversation) -> ConversationRead:
    """学生视角的对话视图：被话题过滤拦下的回合整轮不出现在历史里。

    数据仍留在库里（审计可查），只是不发给学生。拒绝助手回复同样标记为
    blocked，所以这里按 `delivery_status` 过滤就够，不需要按 turn_index 配对——
    同一回合重试会留下多行相同 turn_index，配对反而会认错行。
    """
    read = ConversationRead.model_validate(conversation)
    persisted = {message.id: message for message in conversation.messages}
    for item in read.messages:
        item.agent_role_snapshot = snapshot_from_persisted_message(persisted[item.id]).public_snapshot()
        if item.delivery_status == BLOCKED_DELIVERY_STATUS and item.failure_reason == QUOTA_SETTLEMENT_CODE:
            item.delivery_status = UNSETTLED_DELIVERY_STATUS
    read.messages = [item for item in read.messages if item.delivery_status != BLOCKED_DELIVERY_STATUS]
    return read


async def _validate_stream_answer(
    text: str,
    *,
    skip_direct_answer: bool,
    subject: str,
    question: str,
    model_key: str,
    check_topic: bool = False,
    math_context: list[dict[str, str]] | None = None,
    strict_model: bool = False,
    role_output: bool = False,
):
    started = perf_counter()
    try:
        if issue := reply_quality_issue(text):
            return OutputValidation(False, [issue])
        validation = filter_service.validate_answer(text, skip_direct_answer=skip_direct_answer, subject=subject, question=question)
        if validation.allowed and role_output and unsafe_role_output(text):
            return OutputValidation(False, ["role_output_guard"])
        if math_context and validation.issues == ["direct_answer_detected"] and validation.rule_id in AMBIGUOUS_NUMERIC_RULES:
            # Check every other rule on the original text before spending a review call.
            remaining = filter_service.validate_answer(
                text, subject=subject, question=question, reviewed_math_calculation=True,
            )
            if remaining.allowed and await confirms_intermediate_step(
                math_context, text, model_key, **({"strict_model": True} if strict_model else {}),
            ):
                logger.info("math_intermediate_step_verified rule=%s", validation.rule_id)
                validation = remaining
                check_topic = True
        if validation.allowed and check_topic:
            verdict = await intent_classify_service.classify_topic(
                question=f"学生请求：{question}\n待输出回复：{text}",
                subject=subject,
                model_key=model_key,
                kind="output",
                **({"strict_model": True} if strict_model else {}),
            )
            if verdict == "off_topic":
                return OutputValidation(False, ["off_topic_output"])
            if verdict is None:
                # 分类器不可用时放行规则校验结果（fail-open）：宁可漏检一段，也不能在
                # LLM 抖动时把整批正常答疑中途改写掉。故障见 chat_topic_classify_total。
                logger.warning("output_topic_check_unavailable subject=%s", subject)
        return validation
    finally:
        chat_output_validation_seconds.observe(perf_counter() - started)


async def _repair_math_followup(
    messages: list[dict[str, str]], *, visible: str, question: str, model_key: str, token_limit: int,
    strict_model: bool = False,
) -> str:
    """Generate at most one replacement from the original task, history and image evidence."""
    instruction = (
        "本轮只输出给学生看的简短正文，省略模式、摘要与质量标记。"
        "回到原题所求和学生刚说的话。学生质疑某一步时，说明算完它能够替换原题中的哪个量，换个角度解释，避免重复上次的问题。"
        "学生提交数值时，先独立从题干或题图选对应条件，把代入后的算式列出并重新计算，再与学生的值比较。如果两者不同，指出具体差异，让学生重算。不能只顺着学生的数值判对；核对不清时只请学生核对具体算式。"
        "留下一个学生现在能做的小步骤，不写整题最后结论。"
    )
    repair_messages = [dict(item) for item in messages]
    repair_messages[0]["content"] += "\n" + instruction
    if visible:
        repair_messages.append({"role": "assistant", "content": visible})
        repair_messages[0]["content"] += "最后一条导师消息已展示，只续写缺少的引导。"
    try:
        answer = await asyncio.wait_for(llm_service.complete_response(
            repair_messages, model_key=model_key, max_completion_tokens=min(token_limit, 400),
            raise_on_provider_failure=True,
            **({"strict_model": True} if strict_model else {}),
        ), timeout=15)
    except TimeoutError:
        stage, reason = "completion", "timeout"
    except LLMCallError as exc:
        stage, reason = "completion", exc.code
    else:
        quality = QualitySignalFilter()
        answer = quality.feed(answer) + quality.flush()
        answer = LeadingModeTagParser.TAG_RE.sub("", answer, count=1).strip()
        if not answer:
            stage, reason = "response", "no_visible_content"
        elif re.search(r"</?(?:think|mode|learning_summary)\b|\[\[sig:", answer, re.I):
            stage, reason = "response", "invalid_structure"
        else:
            combined = f"{visible}\n\n{answer}" if visible else answer
            checked = await _validate_stream_answer(
                combined, subject="数学", question=question, model_key=model_key,
                skip_direct_answer=False, check_topic=True, math_context=messages, strict_model=strict_model,
            )
            if checked.allowed:
                logger.info("math_followup_repair outcome=accepted")
                return combined
            _record_stream_safety_rewrite(checked, subject="数学")
            stage, reason = "validation", "safety_rejected"
    logger.warning("math_followup_repair stage=%s reason=%s", stage, reason)
    raise LLMCallError(code=MATH_FOLLOWUP_REPAIR_CODE)


def _record_stream_safety_rewrite(validation: OutputValidation, *, subject: str) -> None:
    reason = validation.issues[0] if validation.issues else "unknown"
    chat_stream_safety_rewrite_total.labels(reason=reason).inc()
    logger.warning("stream_safety_rewrite subject=%s issues=%s rule=%s", subject, ",".join(validation.issues), validation.rule_id)


def _has_academic_history(history_pairs: list[tuple[str, str]], subject: str) -> bool:
    return any(
        role == MessageRole.USER.value
        and filter_service.check_question(content, subject).allowed
        for role, content in history_pairs
    )


def _latest_topic_turn(
    messages: list[Message], *, before_turn: int
) -> tuple[Message | None, Message | None]:
    """Use message order because rejected retries can reuse the same turn index."""
    latest_user = next((
        message for message in reversed(messages)
        if message.role == MessageRole.USER
        and (
            message.delivery_status == "completed" and message.turn_index < before_turn
            or message.delivery_status == BLOCKED_DELIVERY_STATUS and message.turn_index <= before_turn
        )
    ), None)
    if latest_user is None or latest_user.delivery_status != "completed":
        return latest_user, None
    assistant = next((
        message for message in reversed(messages)
        if message.id > latest_user.id
        and message.turn_index == latest_user.turn_index
        and message.role == MessageRole.ASSISTANT
        and message.delivery_status == "completed"
    ), None)
    return latest_user, assistant


def _guard_context(
    messages: list[Message], *, before_turn: int, current_id: int | None,
) -> GuardContext:
    """Only use adjacent, finished turns of the already owner-checked conversation."""
    prior = (m for m in reversed(messages) if current_id is None or m.id < current_id)
    blocked = None
    depth = 0
    reference_time = now_utc()
    for reply, user in zip(prior, prior):
        if not (
            reply.role == MessageRole.ASSISTANT and user.role == MessageRole.USER
            and user.turn_index == reply.turn_index and user.conversation_id == reply.conversation_id
            and user.delivery_status == reply.delivery_status
        ):
            break
        if not blocked and user.delivery_status == "completed" and user.turn_index == before_turn - 1:
            return GuardContext(previous_question=user.content, previous_answer=reply.content)
        if (
            user.delivery_status != BLOCKED_DELIVERY_STATUS or user.turn_index != before_turn
            or not user.created_at or (blocked and user.conversation_id != blocked.conversation_id)
        ):
            break
        timestamp = assume_utc(user.created_at)
        if not timedelta(0) <= reference_time - timestamp <= timedelta(minutes=15):
            break
        # Rejections reuse a turn index. The latest one supplies the only text;
        # older consecutive refusals only limit how long short replies are held.
        blocked = blocked or user
        if user.failure_reason != MEDICAL:
            break
        depth += 1
        if depth >= 5:
            break
        reference_time = timestamp
    if blocked is None:
        return GuardContext()
    return GuardContext(
        blocked_question=blocked.content, medical_depth=depth, after_link=blocked.failure_reason == LINK,
    )


def _topic_verification_key(message: Message) -> str:
    fingerprint = sha256(message.content.encode()).hexdigest()[:24]
    return f"chat:topic_verified:{message.conversation_id}:{message.id}:{fingerprint}"


async def _check_chat_question(
    question: str,
    subject: str,
    *,
    history_pairs: list[tuple[str, str]],
    has_image_turn: bool = False,
    model_key: str | None = None,
    latest_topic_turn: tuple[Message | None, Message | None] | None = None,
    allow_fast_accept: bool = True,
) -> FilterDecision:
    if latest_topic_turn is not None and not has_image_turn:
        return await _check_contextual_topic(
            question, subject, latest_topic_turn, history_pairs=history_pairs, model_key=model_key,
        )

    decision = filter_service.check_question(
        question,
        subject,
        allow_contextual_short_followup=not has_image_turn and _has_academic_history(history_pairs, subject),
    )
    image_needs_review = (
        has_image_turn and latest_topic_turn is not None
        and decision.reason == "subject_not_recognized" and is_valid_subject(subject)
    )
    reply_needs_review = (
        not has_image_turn and decision.reason == "subject_not_recognized"
        and bool(_previous_assistant_prompt(history_pairs)) and _has_academic_history(history_pairs, subject)
    )
    if reply_needs_review or image_needs_review or (decision.allowed and decision.reason.endswith("_candidate")):
        topic = await intent_classify_service.classify_topic(
            question=question, subject=subject, model_key=model_key,
            context=(_previous_user_topic(history_pairs)[:500] + "\n导师上一问：" + history_pairs[-1][1][-360:])
            if reply_needs_review else next((text for role, text in reversed(history_pairs) if role == MessageRole.USER.value), None),
            allow_fast_accept=allow_fast_accept and not has_image_turn and not reply_needs_review,
        )
        if topic != "academic":
            return FilterDecision(False, "topic_classifier_rejected" if topic == "off_topic" else "topic_classifier_unavailable")
        if image_needs_review or reply_needs_review:
            return FilterDecision(True, "topic_verified", subject)
    return decision


def _matches_verified_topic_reply(normalized: str, previous_prompt: str) -> bool:
    # Only use the tutor's final question. A word elsewhere in a long answer is weak evidence.
    final_question = re.search(r"(?:^|[。！？!?])([^。！？!?]{1,160})[？?]\s*$", previous_prompt)
    if not final_question:
        return False
    if CONTEXTUAL_QUICK_REPLY_RE.fullmatch(normalized):
        return True
    reply = normalized.rstrip("。.!！")
    question = filter_service.normalize_text(final_question.group(1))
    ordinal = ORDINAL_TOPIC_REPLY_RE.fullmatch(reply)
    if ordinal and ordinal.group(1) in TOPIC_QUESTION_CHOICE_RE.findall(question):
        return True
    return bool(
        re.fullmatch(r"[\u4e00-\u9fff]{2,12}", reply)
        and not SHORT_FOLLOWUP_BLOCK_RE.search(reply)
        and reply in question
    )


async def _check_contextual_topic(
    question: str,
    subject: str,
    latest_turn: tuple[Message | None, Message | None],
    *,
    history_pairs: list[tuple[str, str]],
    model_key: str | None,
) -> FilterDecision:
    latest_user, assistant = latest_turn
    decision = filter_service.check_question(question, subject)
    if decision.reason in {"empty_question", "blocked_non_subject"}:
        return decision
    if decision.allowed and not decision.reason.endswith("_candidate"):
        return decision

    after_block = latest_user is not None and latest_user.delivery_status == BLOCKED_DELIVERY_STATUS
    previous_prompt = ""
    if assistant is not None and not any(
        text in assistant.content for text in (filter_service.refusal_text, filter_service.legacy_refusal_text)
    ):
        previous_prompt = assistant.content
    # Reuse the existing short-turn detector to choose contextual review only.
    # A fixed reply can skip review only directly after a verified topic and a tutor question.
    normalized = filter_service.normalize_text(question)
    if after_block:
        # Only a real prior exercise can make a context-dependent turn eligible after a refusal.
        if history_pairs and history_pairs[-1][0] == MessageRole.ASSISTANT.value:
            previous_prompt = history_pairs[-1][1]
    contextual = bool(previous_prompt) and filter_service.is_contextual_followup(normalized)
    if not (decision.allowed or contextual or (decision.reason == "subject_not_recognized" and is_valid_subject(subject))):
        return decision

    previous_source = None
    if latest_user is not None and not after_block:
        try:
            previous_source = store.get(_topic_verification_key(latest_user))
        except Exception:
            logger.warning("topic_followup_verification_cache_unavailable")
    if (
        contextual and previous_source in {"llm", "verified_followup"}
        and _matches_verified_topic_reply(normalized, previous_prompt)
    ):
        # Permit one additional grounded reply; the following turn must establish a fresh decision.
        reason = "verified_context_followup" if previous_source == "llm" else "verified_context_followup_limit"
        chat_topic_classify_total.labels(result="verified_context_followup").inc()
        return FilterDecision(True, reason, subject)

    # A Laya-only pass does not renew itself across successive candidate turns.
    must_review = latest_user is not None
    previous_question = latest_user.content if latest_user and not after_block else None
    if subject in DIRECT_IMAGE_SUBJECT_GUIDANCE and latest_user and not after_block and latest_user.attachment:
        image_context = stored_image_context(latest_user.attachment.understanding_json)
        if image_context:
            previous_question = f"{previous_question or ''}\n先前题图识别摘要：{image_context[:2000]}"
    if after_block and previous_prompt:
        # A block disables the shortcut, but the student can return to the prior exercise.
        previous_question = next((text for role, text in reversed(history_pairs) if role == MessageRole.USER.value), None)
    record_model(
        previous_source=previous_source or "unknown",
        contextual_model_eligible=bool(previous_prompt) and not after_block and previous_source == "llm",
    )
    topic = await intent_classify_service.classify_topic_with_source(
        question=question, subject=subject, model_key=model_key,
        context=previous_question,
        followup_prompt=previous_prompt if must_review else None,
        contextual_model_eligible=bool(previous_prompt) and not after_block and previous_source == "llm",
    )
    if topic.label != "academic":
        return FilterDecision(False, "topic_classifier_rejected" if topic.label == "off_topic" else "topic_classifier_unavailable")
    return FilterDecision(True, "topic_verified" if topic.verified_by_llm else "topic_model_academic", decision.subject or subject)


def _history_pairs_before_turn(conversation: Conversation, turn_index: int) -> list[tuple[str, str]]:
    return [
        (message.role.value, message.content)
        for message in conversation.messages
        if message.turn_index < turn_index and message.delivery_status == "completed"
    ]


def _assistant_message_for_turn(db: DbSession, conversation_id: int, turn_index: int) -> Message | None:
    # 被话题过滤拦下的回合其回复也标记为 blocked：既不能在历史里露出，
    # 也不能在重试同一回合时被当成"已回复"而永久复读拒绝话术。
    return db.scalar(
        select(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.turn_index == turn_index,
            Message.role == MessageRole.ASSISTANT,
            Message.delivery_status != BLOCKED_DELIVERY_STATUS,
        )
        .order_by(Message.id.desc())
        .limit(1)
    )


def _user_message_for_turn(db: DbSession, conversation_id: int, turn_index: int) -> Message | None:
    return db.scalar(
        select(Message)
        .options(selectinload(Message.attachment))
        .where(
            Message.conversation_id == conversation_id,
            Message.turn_index == turn_index,
            Message.role == MessageRole.USER,
        )
        .order_by(Message.id.desc())
        .limit(1)
    )


_chat_retrieval_slots = BoundedSemaphore(4)
CHAT_RAG_TIMEOUT_SECONDS = 3.0


def _retrieve_context_for_chat(subject: str, question: str, *, student_grade: int | None = None) -> RetrievalResult:
    if not _chat_retrieval_slots.acquire(blocking=False):
        logger.warning("chat_rag_capacity_exhausted subject=%s", subject)
        return RetrievalResult(context="", chunks=[])
    try:
        with db_pool_scope("chat_rag"), SessionLocal() as session:
            return rag_service.retrieve(
                session, subject, question, student_grade=student_grade, close_read_session=True,
            )
    finally:
        _chat_retrieval_slots.release()


def _get_active_agent_config(db: DbSession) -> AgentConfig | None:
    global _active_agent_config_cache

    now = perf_counter()
    cached_config, expires_at, cached_bind_id = _active_agent_config_cache
    bind_id = id(db.get_bind())
    if cached_bind_id == bind_id and now < expires_at:
        return cached_config

    active_config = db.scalar(
        select(AgentConfig).where(AgentConfig.is_active.is_(True)).order_by(AgentConfig.version.desc())
    )
    _active_agent_config_cache = (active_config, now + AGENT_CONFIG_CACHE_TTL_SECONDS, bind_id)
    return active_config


def invalidate_active_agent_config_cache() -> None:
    global _active_agent_config_cache
    _active_agent_config_cache = (None, 0.0, None)


def _rag_session_cache_key(conversation_id: int) -> str:
    return f"rag_session:{conversation_id}"


def _rag_topic_fingerprint(topic: str) -> str:
    return sha256(topic[:120].encode("utf-8")).hexdigest()[:16]


def _rag_topic_seed(
    retrieval_query: str,
    history_pairs: list[tuple[str, str]],
    *,
    is_short_followup: bool,
) -> str:
    if not is_short_followup:
        return retrieval_query
    for role, content in reversed(history_pairs):
        if role != MessageRole.USER.value or not content.strip():
            continue
        if not _looks_like_short_followup_answer(content):
            return content.strip()
    return retrieval_query


def _load_rag_session_cache(
    db: DbSession,
    *,
    conversation_id: int,
    subject: str,
    agent_version: int,
    topic_fingerprint: str,
) -> RetrievalResult | None:
    try:
        cached_raw = rag_session_store.get(_rag_session_cache_key(conversation_id))
        if not cached_raw:
            return None
        cached = json.loads(cached_raw)
        if not isinstance(cached, dict):
            return None
        if (
            cached.get("subject") != subject
            or cached.get("agent_ver") != agent_version
            or cached.get("topic_fp") != topic_fingerprint
        ):
            return None
        chunk_ids = cached.get("chunk_ids")
        if not isinstance(chunk_ids, list) or not chunk_ids:
            return None
        if any(not isinstance(chunk_id, int) or isinstance(chunk_id, bool) for chunk_id in chunk_ids):
            return None
        rows = db.scalars(
            select(KnowledgeChunk)
            .options(selectinload(KnowledgeChunk.document))
            .where(KnowledgeChunk.id.in_(chunk_ids), KnowledgeChunk.is_disabled.is_(False))
        ).all()
        rows_by_id = {row.id: row for row in rows}
        if len(rows_by_id) != len(chunk_ids):
            return None
        ordered_rows = [rows_by_id[chunk_id] for chunk_id in chunk_ids]
        return RetrievalResult(context=rag_service.format_context(ordered_rows), chunks=ordered_rows)
    except Exception:
        logger.exception("RAG session cache read failed for conversation_id=%s", conversation_id)
        return None


def _store_rag_session_cache(
    *,
    conversation_id: int,
    subject: str,
    agent_version: int,
    topic_fingerprint: str,
    chunks: list[KnowledgeChunk],
) -> None:
    if not chunks:
        return
    try:
        rag_session_store.set(
            _rag_session_cache_key(conversation_id),
            json.dumps(
                {
                    "subject": subject,
                    "agent_ver": agent_version,
                    "topic_fp": topic_fingerprint,
                    "chunk_ids": [chunk.id for chunk in chunks],
                },
                ensure_ascii=False,
            ),
            ttl_seconds=RAG_SESSION_CACHE_TTL_SECONDS,
        )
    except Exception:
        logger.exception("RAG session cache write failed for conversation_id=%s", conversation_id)


def _recommendation_read(row, *, include_solutions: bool) -> QuestionRecommendationRead:
    metadata = row.metadata_json or {}
    document = row.document
    return QuestionRecommendationRead(
        chunk_id=row.id,
        document_id=row.document_id,
        document_filename=document.filename if document else None,
        subject=row.subject,
        resource_type=document.resource_type if document else str(metadata.get("resource_type") or ""),
        grade=metadata.get("grade") or (document.grade if document else None),
        chapter=metadata.get("chapter") or (document.chapter if document else None),
        section=metadata.get("section") or (document.section if document else None),
        difficulty=metadata.get("difficulty") or (document.difficulty if document else None),
        question_number=metadata.get("question_number"),
        question_text=str(metadata.get("question_text") or row.content),
        contains_images=bool(metadata.get("contains_images")),
        image_count=int(metadata.get("image_count") or 0),
        assets=list(metadata.get("asset_refs") or []),
        answer_text=metadata.get("answer_text") if include_solutions else None,
        explanation_text=metadata.get("explanation_text") if include_solutions else None,
    )


def _effective_recommendation_grade(current_user: User, payload: QuestionRecommendationRequest) -> int | None:
    if current_user.role == UserRole.STUDENT:
        return current_user.grade
    return payload.student_grade


def _conversation_recommendation_seed(conversation: Conversation) -> str:
    topic = conversation.topic.strip()
    recent_prompts: list[str] = []
    for message in reversed(conversation.messages):
        if message.role != MessageRole.USER or message.delivery_status != "completed":
            continue
        seed = normalize_conversation_seed(message.content)
        if not seed:
            continue
        if any(seed == existing for existing in recent_prompts):
            continue
        recent_prompts.append(seed)
        if len(recent_prompts) >= 3:
            break

    ordered_parts = [topic, *reversed(recent_prompts)]
    deduped_parts: list[str] = []
    for part in ordered_parts:
        normalized = part.strip()
        if not normalized:
            continue
        if any(normalized in existing or existing in normalized for existing in deduped_parts):
            continue
        deduped_parts.append(normalized)
    return "；".join(deduped_parts)[:500].rstrip("； ")


def _resolve_recommendation_query(
    db: DbSession,
    current_user: User,
    payload: QuestionRecommendationRequest,
) -> str:
    if payload.recommendation_mode == "keyword":
        return payload.question or ""

    conversation = db.scalar(
        select(Conversation)
        .options(_message_load_option())
        .where(
            Conversation.id == payload.conversation_id,
            Conversation.student_id == current_user.id,
            Conversation.deleted_by_student_at.is_(None),
        )
    )
    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    _ensure_subject_enabled(db, conversation.subject)
    seed = _conversation_recommendation_seed(conversation)
    if not seed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Conversation has no usable context")
    return seed


def _physics_resources(subject, question, history, imported):
    if subject != "物理" or not link.enabled():
        return False
    from backend.services.integration_search import route
    material = json.loads(imported["public_json"]) if imported else {}
    seed = material.get("stem_md") or material.get("title") or next((q for role,q in reversed(history) if role == "user" and route(q)[0]), "")
    return bool(route(question, seed, material.get("codes", []))[0])


def _instant_stream(
    *,
    conversation_id: int | None,
    guidance_stage: str,
    content: str,
    request: Request,
    user_message_id: int | None = None,
    unsettled: bool = False,
    hint_id: str | None = None,
    context_chunks: int = 0,
    assets: list[dict[str, Any]] | None = None,
    suggested_replies: list[str] | None = None,
    role_snapshot: ResolvedRoleSnapshot | None = None,
    incentive: dict[str, Any] | None = None,
):
    async def stream():
        counts_sse_connection = not isinstance(request, _BackgroundRequest)
        if counts_sse_connection:
            sse_active_connections.inc()
        try:
            yield _sse_event(
                "meta",
                {
                    "conversation_id": conversation_id,
                    "guidance_stage": guidance_stage,
                    **({"user_message_id": user_message_id} if user_message_id is not None else {}),
                    "queue_waiting_before": 0,
                    "context_chunks": context_chunks,
                    "request_id": getattr(request.state, "request_id", None),
                    **(role_snapshot or ResolvedRoleSnapshot.none()).meta_payload(),
                },
            )
            if hint_id:
                yield _sse_event("chunk", {"content": content, "hint_id": hint_id})
            if unsettled:
                if not hint_id:
                    yield _sse_event("chunk", {"content": content})
                yield _sse_event("error", {"code": QUOTA_SETTLEMENT_CODE, "message": QUOTA_SETTLEMENT_MESSAGE})
                return
            yield _sse_event(
                "done",
                {
                    "content": content,
                    "assets": list(assets or []),
                    "suggested_replies": list(suggested_replies or []),
                    "agent_role_snapshot": role_snapshot.public_snapshot() if role_snapshot else None,
                },
            )
            if incentive and (
                incentive.get("points_awarded")
                or incentive.get("new_badges")
                or incentive.get("level_up")
            ):
                yield _sse_event("incentive", incentive)
        finally:
            if counts_sse_connection:
                sse_active_connections.dec()

    return stream()


async def _generate_suggested_replies(
    *,
    subject: str,
    guidance_stage: GuidanceStage,
    current_question: str,
    assistant_response: str,
    history_pairs: list[tuple[str, str]],
    model_key: str | None,
    strict_model: bool = False,
) -> list[str]:
    started = perf_counter()
    try:
        return await asyncio.wait_for(
            suggested_reply_service.generate(
                subject=subject,
                guidance_stage=guidance_stage,
                current_question=current_question,
                assistant_response=assistant_response,
                history=history_pairs,
                model_key=model_key,
                **({"strict_model": True} if strict_model else {}),
            ),
            timeout=SUGGESTED_REPLIES_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning(
            "suggested_replies_generation_failed subject=%s stage=%s error_type=%s error=%s",
            subject,
            guidance_stage.value,
            type(exc).__name__,
            str(exc)[:300],
        )
        return []
    finally:
        chat_suggested_replies_seconds.observe(perf_counter() - started)


def _normalize_practice_assets(raw_assets: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_assets, list):
        return []
    assets: list[dict[str, Any]] = []
    for item in raw_assets:
        if not isinstance(item, dict):
            continue
        asset_id = str(item.get("asset_id") or "").strip()
        url = str(item.get("url") or "").strip()
        content_type = str(item.get("content_type") or "").strip()
        filename = str(item.get("filename") or asset_id or "asset").strip()
        if not asset_id or not url or not content_type:
            continue
        assets.append(
            {
                "asset_id": asset_id,
                "filename": filename,
                "content_type": content_type,
                "url": url,
                "title": item.get("title"),
                "description": item.get("description"),
            }
        )
    return assets


def _ensure_practice_image_markers(question_text: str, assets: list[dict[str, Any]]) -> str:
    text = question_text.strip()
    if not assets or "【附图" in text:
        return text
    markers = []
    for index, asset in enumerate(assets, start=1):
        if not str(asset.get("content_type") or "").startswith("image/"):
            continue
        title = str(asset.get("title") or asset.get("filename") or "题图").strip()
        markers.append(f"【附图{index}：{title}】")
    if not markers:
        return text
    return f"{text}\n\n{''.join(markers)}"


def _practice_reference_from_metadata(metadata: dict[str, Any]) -> tuple[str | None, str | None]:
    answer_text = str(
        metadata.get("answer_text")
        or metadata.get("answer")
        or metadata.get("correct_answer")
        or metadata.get("standard_answer")
        or ""
    ).strip()
    explanation_text = str(
        metadata.get("explanation_text")
        or metadata.get("explanation")
        or metadata.get("solution_text")
        or metadata.get("analysis_text")
        or ""
    ).strip()
    return answer_text or None, explanation_text or None


def _practice_context(
    *,
    question_text: str,
    answer_text: str | None,
    explanation_text: str | None,
    source: str,
    issued_turn_index: int,
) -> dict[str, Any]:
    return {
        "question_text": question_text.strip(),
        "answer_text": answer_text.strip() if isinstance(answer_text, str) and answer_text.strip() else None,
        "explanation_text": explanation_text.strip() if isinstance(explanation_text, str) and explanation_text.strip() else None,
        "source": source,
        "issued_turn_index": issued_turn_index,
    }


def _physics_practice_from_row(row: Any, *, issued_turn_index: int) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    metadata = row.metadata_json or {}
    assets = _normalize_practice_assets(metadata.get("asset_refs"))
    question_text = str(metadata.get("question_text") or row.content or "").strip()
    question_text = _ensure_practice_image_markers(question_text, assets)
    answer_text, explanation_text = _practice_reference_from_metadata(metadata)
    number = str(metadata.get("question_number") or "").strip()
    title = f"**巩固练习：第{number}题**" if number else "**巩固练习**"
    content = (
        f"{title}\n\n"
        f"{question_text}\n\n"
        "先别急着要答案。请你先完成两步：\n"
        "1. 这道题应该先画哪类物理图景？\n"
        "2. 你判断它属于哪个物理模型？"
    )
    active_practice = _practice_context(
        question_text=question_text,
        answer_text=answer_text,
        explanation_text=explanation_text,
        source="question_bank",
        issued_turn_index=issued_turn_index,
    )
    return content, assets, active_practice


def _generated_physics_practice(
    question: str,
    *,
    profile_summary: dict[str, Any] | None = None,
    issued_turn_index: int,
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    top_error_type = (profile_summary or {}).get("top_error_type")
    top_error_label = (profile_summary or {}).get("top_error_label")
    prefix = f"针对你的高频错因：{top_error_label}\n\n" if top_error_label else ""
    if top_error_type == "formula_misuse":
        stem = (
            "一个电热器标有 $220\\,\\text{V}$、$1100\\,\\text{W}$。现在把它接入实际电压为 $200\\,\\text{V}$ 的电路中。"
        )
        guide = "请先判断应该用额定功率还是实际功率公式，并写出公式适用条件；代入前检查单位。"
        answer_text = "实际功率约为 $909\\,\\text{W}$。"
        explanation_text = "先由额定值求电阻 $R=U^2/P=44\\,\\Omega$，再用实际电压计算 $P=U^2/R$。"
    elif top_error_type == "math_tool":
        stem = "一辆车以 $72\\,\\text{km/h}$ 的速度匀速行驶 $15\\,\\text{min}$，求通过的路程。"
        guide = "请先完成单位换算，再列式；特别检查 $\\text{km/h}$ 到 $\\text{m/s}$、分钟到秒。"
        answer_text = "$18\\,\\text{km}$。"
        explanation_text = "$72\\,\\text{km/h}=20\\,\\text{m/s}$，$15\\,\\text{min}=900\\,\\text{s}$，路程 $s=vt=18000\\,\\text{m}$。"
    elif top_error_type == "concept_confusion":
        stem = "同样大小的压力分别作用在针尖和手掌大小的接触面上，产生的效果明显不同。"
        guide = "请先用生活经验解释压力和压强的区别，再判断哪个物理量随受力面积改变。"
        answer_text = "压力大小相同，但压强不同；受力面积越小，压强越大。"
        explanation_text = "压强 $p=F/S$，压力相同时，接触面积越小压强越大，作用效果越明显。"
    elif top_error_type == "process_analysis":
        stem = "一个物块先沿光滑斜面下滑，随后进入粗糙水平面并逐渐停下。"
        guide = "请先把过程分成两个阶段，分别画出每段的运动状态和受力情况。"
        answer_text = "斜面段加速下滑；水平粗糙段受摩擦力减速，直到停止。"
        explanation_text = "光滑斜面上重力沿斜面分力提供加速度；粗糙水平面上摩擦力方向与运动方向相反。"
    elif any(keyword in question for keyword in ("电路", "电流", "电压", "电阻")):
        stem = (
            "一个电路中有电源、开关、定值电阻 $R_1$ 和滑动变阻器 $R_2$ 串联，"
            "电压表测 $R_2$ 两端电压。闭合开关后，滑片向右移动时，电压表示数发生变化。"
        )
        guide = "请先画等效电路图，并判断电流路径有几条。"
        answer_text = "需要先明确滑动变阻器接入的是哪一段电阻；若接入电阻变大，$R_2$ 分压变大。"
        explanation_text = "串联电路电流相同，分压大小与电阻成正比，不能只凭“向右移动”直接判断。"
    elif any(keyword in question for keyword in ("能量", "机械能", "动能", "势能")):
        stem = "一个小球从光滑斜面顶端由静止释放，滑到底端后进入粗糙水平面并逐渐停下。"
        guide = "请先画能量转化图，标出每一段能量从哪里来、到哪里去。"
        answer_text = "斜面段重力势能转化为动能；粗糙水平面上机械能转化为内能。"
        explanation_text = "光滑斜面近似机械能守恒；水平粗糙段摩擦力做负功，机械能减少。"
    else:
        stem = (
            "一个物块在水平桌面上受到水平向右的拉力 $F=5\\,\\text{N}$，"
            "并做匀速直线运动。物块重力为 $20\\,\\text{N}$。"
        )
        guide = "请先画受力分析图，标出重力、支持力、拉力和摩擦力。"
        answer_text = "摩擦力大小为 $5\\,\\text{N}$，方向水平向左；支持力大小为 $20\\,\\text{N}$。"
        explanation_text = "匀速直线运动表示合力为零，水平方向拉力与摩擦力平衡，竖直方向支持力与重力平衡。"
    content = (
        "**巩固练习（系统生成）**\n\n"
        f"{prefix}"
        f"{stem}\n\n"
        f"{guide}\n"
        "先回答：这题属于什么物理模型？你会列出哪一个方向上的关系式？"
    )
    active_practice = _practice_context(
        question_text=stem,
        answer_text=answer_text,
        explanation_text=explanation_text,
        source="generated",
        issued_turn_index=issued_turn_index,
    )
    return content, [], active_practice


def _build_physics_practice_response(
    db: DbSession,
    *,
    subject: str,
    question: str,
    student_id: int,
    student_grade: int | None,
    issued_turn_index: int,
) -> tuple[str, list[dict[str, Any]], int, dict[str, Any]]:
    profile_summary = physics_error_profile_service.profile_summary(db, student_id=student_id, subject=subject)
    rag_started = perf_counter()
    try:
        rows = rag_service.recommend_questions(
            db,
            subject,
            question,
            student_grade=student_grade,
            limit=1,
            difficulty_preference="basic",
        )
    finally:
        chat_rag_retrieval_seconds.observe(perf_counter() - rag_started)
    if rows:
        content, assets, active_practice = _physics_practice_from_row(rows[0], issued_turn_index=issued_turn_index)
        if profile_summary.get("top_error_label"):
            content = f"针对你的高频错因：{profile_summary['top_error_label']}\n\n{content}"
        return content, assets, 1, active_practice
    content, assets, active_practice = _generated_physics_practice(
        question,
        profile_summary=profile_summary,
        issued_turn_index=issued_turn_index,
    )
    return content, assets, 0, active_practice


def _math_practice_from_row(row: Any, *, issued_turn_index: int) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    metadata = row.metadata_json or {}
    assets = _normalize_practice_assets(metadata.get("asset_refs"))
    question_text = str(metadata.get("question_text") or row.content or "").strip()
    question_text = _ensure_practice_image_markers(question_text, assets)
    answer_text, explanation_text = _practice_reference_from_metadata(metadata)
    number = str(metadata.get("question_number") or "").strip()
    title = f"**数学巩固练习：第{number}题**" if number else "**数学巩固练习**"
    content = (
        f"{title}\n\n"
        f"{question_text}\n\n"
        "先别急着要答案。请你先完成两步：\n"
        "1. 圈出已知量、未知量和目标关系。\n"
        "2. 判断这题应该用定义、公式、图形关系，还是设元列方程。"
    )
    active_practice = _practice_context(
        question_text=question_text,
        answer_text=answer_text,
        explanation_text=explanation_text,
        source="question_bank",
        issued_turn_index=issued_turn_index,
    )
    return content, assets, active_practice


def _generated_math_practice(
    question: str,
    *,
    profile_summary: dict[str, Any] | None = None,
    issued_turn_index: int,
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    top_error_type = (profile_summary or {}).get("top_error_type")
    top_error_label = (profile_summary or {}).get("top_error_label")
    prefix = f"针对你的高频错因：{top_error_label}\n\n" if top_error_label else ""
    if top_error_type == "word_problem_modeling" or any(keyword in question for keyword in ("应用题", "数量关系", "设", "列方程", "行程")):
        stem = "甲、乙两人同时从相距 $600\\,\\text{m}$ 的两地相向而行。甲每分钟走 $70\\,\\text{m}$，乙每分钟走 $50\\,\\text{m}$，几分钟后两人相遇？"
        guide = "请按“识别量→说关系→转方程”来做：先圈出速度、时间、路程，再用一句话说出总路程和两人路程的关系。"
        answer_text = "5 分钟。"
        explanation_text = "两人相向而行，总速度为 $70+50=120\\,\\text{m/min}$，时间 $600\\div120=5$。"
    elif top_error_type == "calculation_error":
        stem = "化简：$3(2x-1)-2(x+4)$。"
        guide = "请先逐项展开，再合并同类项；特别检查负号和括号。"
        answer_text = "$4x-11$。"
        explanation_text = "$3(2x-1)=6x-3$，$-2(x+4)=-2x-8$，合并同类项得到 $4x-11$。"
    elif top_error_type == "concept_confusion":
        stem = "已知函数 $y=2x+1$。请判断当 $x$ 增大时，$y$ 如何变化。"
        guide = "请先用一个具体数值例子建立直觉，再说出一次函数中系数 $2$ 的意义。"
        answer_text = "$y$ 随 $x$ 的增大而增大。"
        explanation_text = "一次函数的系数 $2>0$，表示 $x$ 每增加 1，$y$ 增加 2。"
    else:
        stem = "已知 $2x+3=11$，求 $x$。"
        guide = "请先说出目标是把哪个量单独留下，再说明第一步为什么要两边同时减去 $3$。"
        answer_text = "$x=4$。"
        explanation_text = "两边先减去 3 得 $2x=8$，再两边同时除以 2，得到 $x=4$。"
    content = (
        "**数学巩固练习（系统生成）**\n\n"
        f"{prefix}"
        f"{stem}\n\n"
        f"{guide}\n"
        "最后一步计算请你自己完成，我可以继续帮你检查思路。"
    )
    active_practice = _practice_context(
        question_text=stem,
        answer_text=answer_text,
        explanation_text=explanation_text,
        source="generated",
        issued_turn_index=issued_turn_index,
    )
    return content, [], active_practice


def _build_math_practice_response(
    db: DbSession,
    *,
    subject: str,
    question: str,
    student_id: int,
    student_grade: int | None,
    issued_turn_index: int,
) -> tuple[str, list[dict[str, Any]], int, dict[str, Any]]:
    profile_summary = subject_profile_service.profile_summary(db, student_id=student_id, subject=subject)
    rag_started = perf_counter()
    try:
        rows = rag_service.recommend_questions(
            db,
            subject,
            question,
            student_grade=student_grade,
            limit=1,
            difficulty_preference="basic",
        )
    finally:
        chat_rag_retrieval_seconds.observe(perf_counter() - rag_started)
    if rows:
        content, assets, active_practice = _math_practice_from_row(rows[0], issued_turn_index=issued_turn_index)
        if profile_summary.get("top_error_label"):
            content = f"针对你的高频错因：{profile_summary['top_error_label']}\n\n{content}"
        return content, assets, 1, active_practice
    content, assets, active_practice = _generated_math_practice(
        question,
        profile_summary=profile_summary,
        issued_turn_index=issued_turn_index,
    )
    return content, assets, 0, active_practice


def _physics_error_record_evidence(prompt_question: str, history_pairs: list[tuple[str, str]]) -> str:
    current = prompt_question.strip()
    if "：" in current:
        suffix = current.rsplit("：", 1)[-1].strip()
        if suffix:
            return suffix
    if ":" in current:
        suffix = current.rsplit(":", 1)[-1].strip()
        if suffix:
            return suffix
    for role, content in reversed(history_pairs):
        if role == MessageRole.USER.value and content.strip():
            return content.strip()
    return current


def _physics_error_record_response(error_type: str, knowledge_point: str | None, profile_summary: dict[str, Any]) -> str:
    label = profile_summary.get("top_error_label") or error_type
    count = int(profile_summary.get("error_counts", {}).get(error_type, 0))
    point_text = f"；关联知识点：{knowledge_point}" if knowledge_point else ""
    return (
        f"已记录到物理错因档案：{label}{point_text}。\n\n"
        f"这类错因目前累计 {count} 次。后面你说“再来一题”时，我会优先围绕这个弱点出巩固题。"
    )


def _subject_error_record_response(subject: str, error_type: str, knowledge_point: str | None, profile_summary: dict[str, Any]) -> str:
    label = profile_summary.get("top_error_label") or error_type
    count = int(profile_summary.get("error_counts", {}).get(error_type, 0))
    point_text = f"；关联知识点：{knowledge_point}" if knowledge_point else ""
    return (
        f"已记录到{subject}错因档案：{label}{point_text}。\n\n"
        f"这类错因目前累计 {count} 次。后面你说“再来一题”时，我会优先围绕这个弱点出巩固题。"
    )


def _english_vocabulary_response(result: dict[str, Any]) -> str:
    added = [str(word) for word in result.get("added", [])]
    if added:
        return (
            f"已加入英语词汇 DNA：{', '.join(added)}。\n\n"
            "下一次复习时，先说词义和词性，再用它自己造一个短句。"
        )
    return "这次没有识别到新的英文词汇。你可以直接发：把 photosynthesis 存入词汇DNA。"


def _chinese_material_response(result: dict[str, Any]) -> str:
    tags = [str(tag) for tag in result.get("tags", []) if str(tag).strip()]
    tag_text = "、".join(tags) if tags else "待归类"
    return (
        f"已存入语文素材库，标签：{tag_text}。\n\n"
        "写作时你可以说“帮我找关于某个主题的素材”，我会优先从素材库里帮你调取。"
    )


def _record_turn_incentives(
    db: DbSession,
    *,
    student_id: int,
    conversation_id: int,
    turn_index: int,
    subject: str,
    followup_answered: bool,
    practice_review_turn: bool,
    response_text: str,
    incentive_params: dict[str, Any] | None,
    llm_quality: str | None = None,
) -> dict[str, Any] | None:
    params = incentive_params or {}
    if not params.get("enabled"):
        return None
    if followup_answered and params.get("followup_min_interval_seconds", 0) > 0:
        recent_followup = db.scalar(
            select(StudentIncentiveEvent.id).where(
                StudentIncentiveEvent.student_id == student_id,
                StudentIncentiveEvent.event_type == "followup_answered",
                StudentIncentiveEvent.created_at
                >= now_utc() - timedelta(seconds=params["followup_min_interval_seconds"]),
            ).limit(1)
        )
        followup_answered = recent_followup is None
    verdict = incentive_service.extract_practice_verdict(response_text) if practice_review_turn else None
    drafts = incentive_service.evaluate_turn(
        student_id=student_id,
        conversation_id=conversation_id,
        turn_index=turn_index,
        subject=subject,
        followup_answered=followup_answered,
        practice_verdict=verdict,
        first_learning_turn_today=True,
        params=params,
    )
    if llm_quality:
        for draft in drafts:
            draft.payload["llm_quality"] = llm_quality
    if not drafts:
        return None
    return incentive_service.record_events(
        db,
        student_id=student_id,
        drafts=drafts,
        params=params,
    ).as_dict()


def _persist_direct_assistant_response(
    db: DbSession,
    *,
    conversation: Conversation,
    user_turn_index: int,
    subject: str,
    guidance_stage: GuidanceStage,
    selected_model_key: str,
    response_text: str,
    assets: list[dict[str, Any]] | None = None,
    active_practice: dict[str, Any] | None = None,
    student_id: int | None = None,
    followup_answered: bool = False,
    practice_review_turn: bool = False,
    incentive_params: dict[str, Any] | None = None,
    attempt: ChatRequestAttempt | None = None,
) -> tuple[str, list[dict[str, Any]], dict[str, Any] | None]:
    response_assets = list(assets or [])
    conversation.subject = subject
    conversation.guidance_stage = guidance_stage
    if active_practice is not None:
        conversation.active_practice = active_practice
    db.add(conversation)
    existing_assistant = _assistant_message_for_turn(db, conversation.id, user_turn_index)
    if existing_assistant:
        db.commit()
        return existing_assistant.content, list(existing_assistant.assets or []), None

    assistant_message = Message(
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT,
        content=response_text,
        assets=response_assets,
        turn_index=user_turn_index,
        guidance_stage=guidance_stage,
        llm_model_key=selected_model_key,
    )
    db.add(assistant_message)
    db.flush()
    if attempt is not None:
        attempt.assistant_message_id = assistant_message.id
    grant = None
    if student_id is not None:
        grant = _record_turn_incentives(
            db,
            student_id=student_id,
            conversation_id=conversation.id,
            turn_index=user_turn_index,
            subject=subject,
            followup_answered=followup_answered,
            practice_review_turn=practice_review_turn,
            response_text=response_text,
            incentive_params=incentive_params,
        )
    guidance_stage_total.labels(stage=guidance_stage.value).inc()
    db.commit()
    return response_text, response_assets, grant


def _complete_early_special_response(
    db: DbSession,
    *,
    conversation: Conversation,
    user_turn_index: int,
    current_user: User,
    payload: ChatRequest,
    request: Request,
    request_fingerprint: str,
    subject: str,
    guidance_stage: GuidanceStage,
    selected_model_key: str,
    response_text: str,
    assets: list[dict[str, Any]] | None = None,
    context_chunks: int = 0,
    active_practice: dict[str, Any] | None = None,
    role_snapshot: ResolvedRoleSnapshot,
    incentive_params: dict[str, Any] | None = None,
    followup_answered: bool = False,
) -> StreamingResponse:
    bypassed_role = role_snapshot.bypassed()
    response_text, response_assets, grant = _persist_direct_assistant_response(
        db,
        attempt=getattr(request.state, "chat_attempt", None),
        conversation=conversation,
        user_turn_index=user_turn_index,
        subject=subject,
        guidance_stage=guidance_stage,
        selected_model_key=selected_model_key,
        response_text=response_text,
        assets=assets,
        active_practice=active_practice,
        student_id=current_user.id,
        followup_answered=followup_answered,
        incentive_params=incentive_params,
    )
    if payload.request_id:
        request_replay_service.mark_completed(
            user_id=current_user.id,
            request_id=payload.request_id,
            question_hash=request_fingerprint,
            conversation_id=conversation.id,
            turn_index=user_turn_index,
            subject=subject,
            guidance_stage=guidance_stage,
            final_content=response_text,
            assets=response_assets,
            role_snapshot=bypassed_role.replay_snapshot(),
        )
    return StreamingResponse(
        _instant_stream(
            conversation_id=conversation.id,
            guidance_stage=guidance_stage.value,
            content=response_text,
            request=request,
            context_chunks=context_chunks,
            assets=response_assets,
            role_snapshot=bypassed_role,
            incentive=grant,
        ),
        media_type="text/event-stream",
    )


def _ensure_conversation(db: DbSession, student_id: int, payload: ChatRequest) -> Conversation:
    if payload.conversation_id:
        history_started = perf_counter()
        conversation = db.scalar(
            select(Conversation)
            .options(_message_load_option())
            .where(
                Conversation.id == payload.conversation_id,
                Conversation.student_id == student_id,
                Conversation.deleted_by_student_at.is_(None),
            )
        )
        chat_history_load_seconds.observe(perf_counter() - history_started)
        if not conversation:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
        if conversation.is_archived:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="归档对话仅可查看，请先恢复为未归档对话")
        if conversation.resolved:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="已解决对话仅可查看，请先恢复为继续思考")
        return conversation

    _ensure_active_conversation_capacity(db, student_id, action="新建对话")
    conversation = Conversation(student_id=student_id, subject=payload.subject)
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return conversation


def _persist_user_turn(
    db: DbSession,
    *,
    conversation: Conversation,
    student_id: int,
    content: str,
    model_key: str,
    role_revision_id: int | None,
    turn_index: int,
    stored_attachment: StoredChatAttachment | None,
    edited_message: Message | None = None,
    attempt: ChatRequestAttempt | None = None,
) -> tuple[Message, ChatMessageAttachment | None]:
    teach_back.guard_ordinary(db, conversation.id, lock=True)
    user_message = edited_message or Message(
        conversation_id=conversation.id,
        role=MessageRole.USER,
        content=content,
        delivery_status="pending",
        turn_index=turn_index,
        guidance_stage=conversation.guidance_stage,
    )
    if edited_message is not None:
        user_message.content = content
        user_message.delivery_status = "pending"
        user_message.failure_reason = None
        user_message.guidance_stage = conversation.guidance_stage
    user_message.llm_model_key = model_key
    user_message.agent_role_revision_id = role_revision_id
    user_message.agent_role_snapshot = None
    attachment_record = edited_message.attachment if edited_message else None
    try:
        db.add(user_message)
        db.flush()
        if attempt is not None:
            attempt.user_message_id = user_message.id
        if stored_attachment:
            attachment_record = ChatMessageAttachment(
                message_id=user_message.id,
                owner_student_id=student_id,
                storage_key=stored_attachment.storage_key,
                original_filename=stored_attachment.original_filename,
                mime_type=stored_attachment.mime_type,
                file_size=stored_attachment.file_size,
                sha256=stored_attachment.sha256,
            )
            db.add(attachment_record)
        db.commit()
    except Exception:
        db.rollback()
        if stored_attachment:
            chat_attachment_service.delete(stored_attachment.storage_key)
        raise
    db.refresh(user_message)
    if attachment_record:
        db.refresh(attachment_record)
    return user_message, attachment_record


def _mark_turn_blocked(db: DbSession, user_message: Message, *, block_reason: str) -> None:
    """把被拦下的学生消息标记为 blocked：数据库与审计可见，学生历史里不可见。

    直接改 `_persist_user_turn` 返回的 ORM 对象，不按 turn_index 重查——
    同一回合重试会产生多行，重查会命中错误的那一行。
    """
    user_message.delivery_status = BLOCKED_DELIVERY_STATUS
    user_message.failure_reason = block_reason[:500]
    db.add(user_message)
    db.commit()


def _normalize_chat_message_content(message: str, *, has_attachment: bool) -> str:
    trimmed = (message or "").strip()
    if trimmed:
        return trimmed
    if has_attachment:
        return IMAGE_ONLY_MESSAGE_PLACEHOLDER
    return ""


async def _parse_stream_request_payload(request: Request) -> tuple[ChatRequest, UploadFile | None]:
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        image_items = [item for item in form.getlist("image") if item]
        if len(image_items) > 1:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only one chat image is allowed")
        image = image_items[0] if image_items else None
        if image is not None and not all(hasattr(image, attr) for attr in ("filename", "content_type", "read")):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid chat image upload")
        conversation_id_raw = str(form.get("conversation_id") or "").strip()
        request_id_raw = str(form.get("request_id") or "").strip()
        role_id_raw = str(form.get("role_id") or "").strip()
        retry_image_refs = form.getlist("retry_image_message_id")
        role_retry_flags = form.getlist("retry_without_role")
        origin_refs = form.getlist("question_input_origin")
        if len(retry_image_refs) > 1 or len(origin_refs) > 1 or len(role_retry_flags) > 1:
            raise HTTPException(422, "Invalid chat payload")
        try:
            payload = ChatRequest.model_validate(
                {
                    "subject": str(form.get("subject") or "").strip(),
                    "message": str(form.get("message") or ""),
                    "conversation_id": conversation_id_raw or None,
                    "edit_message_id": str(form.get("edit_message_id") or "").strip() or None,
                    "request_id": request_id_raw or None,
                    "retry_of": str(form.get("retry_of") or "").strip() or None,
                    **({"retry_image_message_id": retry_image_refs[0]} if retry_image_refs else {}),
                    "llm_model": str(form.get("llm_model") or "").strip() or None,
                    "explicit_model": str(form.get("explicit_model") or "false"),
                    "deep_reasoning": str(form.get("deep_reasoning") or "false"),
                    "role_id": role_id_raw or None,
                    "retry_without_role": role_retry_flags[0] if role_retry_flags else False,
                    "question_input_origin": json.loads(str(origin_refs[0])) if origin_refs else None,
                }
            )
        except (ValidationError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid chat payload") from exc
        return payload, image

    body = await request.json()
    try:
        return ChatRequest.model_validate(body), None
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid chat payload") from exc


def _build_filter_question(*, payload_message: str, understanding: ImageUnderstandingResult | None) -> str:
    payload_text = (payload_message or "").strip()
    if understanding is None:
        return payload_text
    if payload_text and understanding.filter_text:
        return f"{payload_text}\n{understanding.filter_text}".strip()
    return payload_text or understanding.filter_text


def _build_prompt_question(*, payload_message: str, subject: str, understanding: ImageUnderstandingResult | None) -> str:
    payload_text = (payload_message or "").strip()
    if payload_text:
        return payload_text
    if understanding and understanding.prompt_summary:
        return understanding.prompt_summary
    return socratic_service.placeholder_question(subject)


def _build_short_circuit_reply(subject: str, understanding: ImageUnderstandingResult | None = None) -> str:
    if understanding and not understanding.is_academic:
        return socratic_service.image_off_topic_text()
    if understanding and understanding.suggested_subject:
        return f"这张图看起来是{understanding.suggested_subject}。你想按{understanding.suggested_subject}讨论哪一道题或哪一步？"
    if understanding and understanding.task_status == "target_unclear":
        choices = understanding.target_choices
        if len(choices) >= 2:
            labels = "、".join(f"第{number}题" for number in choices)
            return f"图上有{labels}。你想先看哪一道题、哪一小问？告诉我题号就可以。"
        return "你想问图里的哪一道题或哪一步？告诉我题号、小问，或你卡住的地方就可以。"
    if understanding and understanding.task_status == "missing":
        missing = {
            "prompt": "题干或它引用的材料", "formula": "公式或符号",
            "value": "所需的数值和单位", "scale": "所需的刻度读数",
            "direction": "图中所需的箭头方向", "diagram": "用到的图示或标注",
            "answer": "你想核对的手写作答",
        }.get(understanding.missing_kind, "所需的关键条件")
        target = understanding.target_label or "当前小问"
        return f"{target}里，我还没能确认{missing}。可以直接补充这一项，或只拍它所在的局部。"
    return socratic_service.image_low_confidence_text(
        subject,
        image_summary=understanding.prompt_summary if understanding else None,
        quality_issues=understanding.quality_issues if understanding else None,
        uncertainties=understanding.uncertainties if understanding else None,
    )


def _should_short_circuit_image_turn(
    *,
    payload_message: str,
    understanding: ImageUnderstandingResult | None,
) -> bool:
    if not understanding or not understanding.must_short_circuit:
        return False
    if understanding.is_academic:
        return True
    return not (payload_message or "").strip()


def _build_image_grounded_fallback(
    *,
    fallback_text: str,
    subject: str,
    understanding: ImageUnderstandingResult | None,
) -> str:
    if not understanding or understanding.confidence_level == "low":
        return fallback_text
    summary = " ".join((understanding.prompt_summary or "").split())
    if not summary:
        return fallback_text
    if len(summary) > 160:
        summary = f"{summary[:160].rstrip()}..."
    return f"我识别到这张{subject}题图里主要有：{summary}\n\n{fallback_text}"


def _chat_model_read_from_config(db: DbSession, current_user: User, model: LLMModelConfig, reasoning_options: dict) -> ChatModelOptionRead:
    policy = model.quota_policy
    snapshot = llm_quota_service.quota_snapshot_for_user(db=db, user=current_user, model_config=model)
    return ChatModelOptionRead(
        key=model.model_key,
        name=model.display_name,
        description=model.description,
        supports_deep_reasoning=bool(reasoning_options),
        reasoning_defaults_to_low="reasoning_effort" in reasoning_options,
        billing_mode=(policy.billing_mode.value if policy else QuotaBillingMode.FREE_LOCAL.value),
        quota=ChatModelQuotaRead(**snapshot.__dict__),
    )


@router.get("/models", response_model=list[ChatModelOptionRead])
def list_chat_models(db: DbSession, current_user: CurrentUser) -> list[ChatModelOptionRead]:
    configured = db.scalars(
        chat_model_menu_query()
        .options(
            selectinload(LLMModelConfig.quota_policy),
            selectinload(LLMModelConfig.provider_account).load_only(
                LLMProviderAccount.provider_name, LLMProviderAccount.is_enabled,
                LLMProviderAccount.base_url,
            ),
        )
    ).all()
    assignments = read_chat_assignments(db)
    if configured:
        visible = [model for model in configured if assignments.allows_student_model(model.model_key)]
        return [
            _chat_model_read_from_config(db, current_user, model, reasoning_options)
            for model, reasoning_options in zip(visible, llm_service.chat_menu_reasoning(visible), strict=True)
        ]
    return [
        ChatModelOptionRead(
            **item,
            supports_deep_reasoning=llm_service.supports_deep_reasoning(item["key"]),
            quota=ChatModelQuotaRead(quota_exhausted=False, message="默认模型"),
        )
        for item in llm_service.chat_model_options() if assignments.allows_student_model(item["key"])
    ]


@router.get("/models/status", response_model=list[ChatModelStatusRead], response_model_exclude_none=True)
async def list_chat_model_statuses(db: DbSession, current_user: CurrentUser) -> list[ChatModelStatusRead]:
    assignments = read_chat_assignments(db)
    return [
        ChatModelStatusRead(**item) for item in await llm_service.chat_model_statuses()
        if assignments.allows_student_model(item["key"])
    ]


@router.get("/subjects", response_model=list[ChatSubjectOptionRead])
def list_chat_subjects(db: DbSession, current_user: CurrentUser) -> list[ChatSubjectOptionRead]:
    enabled = get_enabled_subjects(db)
    if not enabled:
        return []
    rows = db.execute(
        select(KnowledgeDocument.subject, KnowledgeDocument.resource_type)
        .join(KnowledgeChunk, KnowledgeChunk.document_id == KnowledgeDocument.id)
        .where(
            KnowledgeDocument.subject.in_(enabled),
            KnowledgeDocument.status == DocumentStatus.COMPLETED,
            KnowledgeChunk.is_disabled.is_(False),
        )
        .distinct()
    ).all()
    resource_types_by_subject: dict[str, set[str]] = {}
    for subject, resource_type in rows:
        resource_types_by_subject.setdefault(subject, set()).add(str(resource_type or ""))

    return [
        ChatSubjectOptionRead(
            name=subject,
            knowledge_base_available=bool(resource_types_by_subject.get(subject)),
            question_bank_available=bool(resource_types_by_subject.get(subject, set()) & QUESTION_RESOURCE_TYPES),
        )
        for subject in enabled
    ]


@router.get("/history", response_model=list[ConversationRead | ConversationSummaryRead])
def list_conversations(
    db: DbSession, current_user: CurrentUser, include_archived: bool = False, summary: bool = False,
) -> list[ConversationRead | ConversationSummaryRead]:
    query = (
        select(Conversation)
        .where(Conversation.student_id == current_user.id, Conversation.deleted_by_student_at.is_(None))
        .order_by(Conversation.is_pinned.desc(), func.coalesce(Conversation.last_message_at, Conversation.created_at).desc(), Conversation.id.desc())
    )
    if not include_archived:
        query = query.where(Conversation.is_archived.is_(False))
    if summary:
        # Match Python str.strip(), including full-width whitespace in older questions.
        whitespace = "".join(chr(code) for code in (
            *range(9, 14), *range(28, 33), 0x85, 0xA0, 0x1680,
            *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000,
        ))
        trim = func.trim if db.get_bind().dialect.name == "sqlite" else func.btrim
        seed = (
            select(Message.content)
            .where(
                Message.conversation_id == Conversation.id,
                Message.role == MessageRole.USER,
                Message.delivery_status == "completed",
                trim(Message.content, whitespace) != "",
            )
            .order_by(Message.id)
            .limit(1)
            .scalar_subquery()
        )
        fields = tuple(field for field in ConversationSummaryRead.model_fields if field != "topic")
        summaries = query.with_only_columns(
            *(getattr(Conversation, field) for field in fields), seed.label("seed"),
        )
        return [
            ConversationSummaryRead(
                **{field: row[field] for field in fields},
                topic=summarize_conversation_topic(row.subject, row.seed),
            )
            for row in db.execute(summaries).mappings()
        ]
    return [_student_conversation_read(item) for item in db.scalars(query.options(_history_message_load_option()))]


@router.patch("/{conversation_id}/archive", response_model=ConversationRead)
def archive_conversation(conversation_id: int, payload: ArchiveConversationRequest, db: DbSession, current_user: CurrentUser) -> ConversationRead:
    conversation = db.scalar(select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.student_id == current_user.id,
        Conversation.deleted_by_student_at.is_(None),
    ))
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conversation.is_archived and not payload.is_archived:
        _ensure_active_conversation_capacity(db, current_user.id, action="恢复这个对话")
    conversation.is_archived = payload.is_archived
    if payload.is_archived:
        teach_back.invalidate(db, conversation.id)
    db.commit()
    db.refresh(conversation)
    return _student_conversation_read(conversation)


@router.patch("/{conversation_id}/pin", response_model=ConversationRead)
def pin_conversation(conversation_id: int, payload: PinConversationRequest, db: DbSession, current_user: CurrentUser) -> ConversationRead:
    conversation = db.scalar(select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.student_id == current_user.id,
        Conversation.deleted_by_student_at.is_(None),
    ))
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conversation.is_pinned = payload.is_pinned
    db.commit()
    db.refresh(conversation)
    return _student_conversation_read(conversation)


@router.get("/history/{conversation_id}", response_model=ConversationRead)
def get_conversation(conversation_id: int, db: DbSession, current_user: CurrentUser) -> ConversationRead:
    conversation = db.scalar(
        select(Conversation)
        .options(_history_message_load_option())
        .where(
            Conversation.id == conversation_id,
            Conversation.student_id == current_user.id,
            Conversation.deleted_by_student_at.is_(None),
        )
    )
    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    result = _student_conversation_read(conversation)
    if conversation.subject == "物理" and current_user.role == UserRole.STUDENT:
        result.teach_back = teach_back.summary(db, conversation, current_user)
        ctx = link.context_row(db, conversation_id)
        if ctx and not conversation.is_archived:
            link.context_owner(db, current_user.id, ctx)
            result.has_integration_context = True
            hints = dict(integration_sql(db, "SELECT message_id,hint_id FROM integration_hint WHERE conversation_id=:c AND user_key=:u AND message_id IS NOT NULL", c=conversation_id, u=ctx["user_key"]).all())
            for item in result.messages:
                item.hint_id = hints.get(item.id)
        if link.enabled() and not conversation.is_archived:
            from backend.services.integration_search import route
            questions = {m.turn_index:m.content for m in result.messages if m.role == MessageRole.USER and m.delivery_status == "completed"}
            seed = ""
            for item in result.messages:
                if item.role == MessageRole.ASSISTANT and item.delivery_status == "completed":
                    q = questions.get(item.turn_index, "")
                    item.physics_resources = bool(route(q, seed)[0])
                    if route(q)[0]:
                        seed = q
    return result


@router.get("/attachments/{attachment_id}")
def get_chat_attachment(attachment_id: int, db: DbSession, current_user: CurrentUser):
    attachment = db.scalar(select(ChatMessageAttachment).where(ChatMessageAttachment.id == attachment_id))
    if not attachment or attachment.owner_student_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found")
    file_path = chat_attachment_service.resolve_path(attachment.storage_key)
    if not file_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found")
    media_type = mimetypes.guess_type(file_path.name)[0] or attachment.mime_type or "application/octet-stream"
    return FileResponse(file_path, media_type=media_type, filename=attachment.original_filename)


@router.post("/{conversation_id}/resolve", response_model=ConversationRead)
def resolve_conversation(
    conversation_id: int,
    payload: ResolveConversationRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> ConversationRead:
    conversation = db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.student_id == current_user.id,
            Conversation.deleted_by_student_at.is_(None),
        )
    )
    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    grant: dict[str, Any] | None = None
    first_resolve = payload.resolved and not conversation.resolved
    conversation.resolved = payload.resolved
    if payload.resolved:
        teach_back.invalidate(db, conversation.id)
    db.add(conversation)
    if first_resolve:
        active_config = _get_active_agent_config(db)
        params = incentive_service.resolve_config(active_config.guidance_params if active_config else None)
        if params.get("enabled"):
            snapshot = incentive_service.conversation_signal_snapshot(db, conversation.id)
            had_followup = bool(
                db.scalar(
                    select(StudentIncentiveEvent.id).where(
                        StudentIncentiveEvent.student_id == current_user.id,
                        StudentIncentiveEvent.conversation_id == conversation.id,
                        StudentIncentiveEvent.event_type == "followup_answered",
                    ).limit(1)
                )
            )
            reflection = payload.reflection
            if reflection:
                recent_reflections = db.scalars(
                    select(StudentIncentiveEvent)
                    .where(
                        StudentIncentiveEvent.student_id == current_user.id,
                        StudentIncentiveEvent.event_type == "reflection_submitted",
                    )
                    .order_by(StudentIncentiveEvent.created_at.desc())
                    .limit(5)
                ).all()
                if any(
                    incentive_service.reflections_are_similar(
                        str((item.payload or {}).get("reflection") or ""),
                        reflection,
                    )
                    for item in recent_reflections
                ):
                    reflection = None
            drafts = incentive_service.evaluate_resolve(
                conversation_id=conversation.id,
                subject=conversation.subject,
                user_turn_count=snapshot["user_turn_count"],
                had_followup=had_followup,
                had_fallback=snapshot["had_fallback"],
                reflection=reflection,
                params=params,
            )
            if drafts:
                grant = incentive_service.record_events(
                    db,
                    student_id=current_user.id,
                    drafts=drafts,
                    params=params,
                ).as_dict()
    db.commit()
    db.refresh(conversation)
    return _student_conversation_read(conversation).model_copy(update={"incentive": grant})


@router.delete("/{conversation_id}")
def delete_conversation(conversation_id: int, db: DbSession, current_user: CurrentUser, request: Request) -> dict[str, str]:
    conversation = db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.student_id == current_user.id,
            Conversation.deleted_by_student_at.is_(None),
        )
    )
    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    conversation.deleted_by_student_at = datetime.now(UTC)
    teach_back.invalidate(db, conversation.id)
    db.add(conversation)
    db.commit()
    audit_service.log(
        db,
        actor=current_user,
        action="student_clear_conversation",
        target_type="conversation",
        target_id=str(conversation_id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"student_id": current_user.id, "subject": conversation.subject},
    )
    return {"status": "deleted"}


def _ensure_subject_enabled(db: Session, subject: str) -> None:
    if subject not in get_enabled_subjects(db):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=SUBJECT_DISABLED_MESSAGE)


@router.post("/recommendations", response_model=list[QuestionRecommendationRead])
async def recommend_questions(
    payload: QuestionRecommendationRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> list[QuestionRecommendationRead]:
    if not is_valid_subject(payload.subject):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unsupported subject")
    ensure_chat_allowed(current_user)
    _ensure_subject_enabled(db, payload.subject)
    # 话题分类要在事件循环上 await；DB 查询与向量检索是同步阻塞的，放进线程池，避免卡住其他请求。
    recommendation_query = await asyncio.to_thread(_resolve_recommendation_query, db, current_user, payload)
    if reason := GuardContext().reason(recommendation_query):
        raise HTTPException(status_code=400, detail=REFUSALS[reason])
    decision = await _check_chat_question(
        recommendation_query,
        payload.subject,
        history_pairs=[],
        model_key=None,
        allow_fast_accept=False,
    )
    if not decision.allowed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Question is not a supported academic prompt")

    subject = decision.subject or payload.subject
    include_solutions = bool(payload.include_solutions and current_user.role in {UserRole.TEACHER, UserRole.ADMIN})
    rows = await asyncio.to_thread(
        rag_service.recommend_questions,
        db,
        subject,
        recommendation_query,
        student_grade=_effective_recommendation_grade(current_user, payload),
        limit=payload.limit,
        difficulty_preference=payload.difficulty_preference,
    )
    return [_recommendation_read(row, include_solutions=include_solutions) for row in rows]


def _chat_attempt(db: DbSession, user_id: int, request_id: str) -> ChatRequestAttempt | None:
    return db.scalar(select(ChatRequestAttempt).where(
        ChatRequestAttempt.user_id == user_id,
        ChatRequestAttempt.request_id_hash == sha256(request_id.encode()).hexdigest(),
    ))


def _replay_persisted_chat(
    db: DbSession, request: Request, attempt: ChatRequestAttempt, request_id: str,
) -> StreamingResponse | None:
    if attempt.status not in {"completed", "running", UNSETTLED_DELIVERY_STATUS} or not attempt.assistant_message_id or not attempt.user_message_id:
        return None
    user_message = db.get(Message, attempt.user_message_id)
    assistant = db.get(Message, attempt.assistant_message_id)
    if (
        user_message is None or assistant is None
        or user_message.role != MessageRole.USER or assistant.role != MessageRole.ASSISTANT
        or assistant.conversation_id != user_message.conversation_id
        or assistant.turn_index != user_message.turn_index
    ):
        return None
    conversation = db.get(Conversation, user_message.conversation_id)
    if conversation is None or conversation.student_id != attempt.user_id or conversation.deleted_by_student_at is not None:
        return None
    unsettled = attempt.status == UNSETTLED_DELIVERY_STATUS
    if unsettled and (
        user_message.delivery_status != UNSETTLED_DELIVERY_STATUS
        or assistant.delivery_status != BLOCKED_DELIVERY_STATUS or assistant.failure_reason != QUOTA_SETTLEMENT_CODE
    ):
        return None
    if attempt.status == "running":
        if user_message.delivery_status != "completed" or assistant.delivery_status != "completed":
            return None
        replay = request_replay_service.load(user_id=attempt.user_id, request_id=request_id)
        if (
            replay is None or replay.status != "completed"
            or replay.conversation_id != conversation.id or replay.turn_index != user_message.turn_index
            or replay.final_content != assistant.content
        ):
            return None
    return StreamingResponse(_instant_stream(
        conversation_id=conversation.id,
        user_message_id=user_message.id,
        unsettled=unsettled,
        hint_id=integration_sql(db, "SELECT hint_id FROM integration_hint WHERE message_id=:m AND conversation_id=:c", m=assistant.id, c=conversation.id).scalar() if link.context_row(db,conversation.id) else None,
        guidance_stage=assistant.guidance_stage.value,
        content=assistant.content,
        assets=list(assistant.assets or []),
        suggested_replies=list(assistant.suggested_replies or []),
        role_snapshot=snapshot_from_persisted_message(assistant),
        request=request,
    ), media_type="text/event-stream")


def _retry_chat_parent(
    db: DbSession, user_id: int, request_id: str, draft: ChatRetryCheck,
    *, allow_implicit_image: bool = False,
) -> ChatRequestAttempt:
    parent = _chat_attempt(db, user_id, request_id)
    if parent is None:
        raise HTTPException(404, "原请求不存在")
    original = db.get(Message, parent.user_message_id) if parent.user_message_id else None
    attachment = original.attachment if original is not None else None
    image_message_id = attachment.message_id if attachment is not None else None
    conversation = db.get(Conversation, draft.conversation_id)
    # SQLite returns naive UTC timestamps.
    expires_at = parent.updated_at.replace(tzinfo=UTC) + timedelta(
        seconds=get_settings().chat_request_replay_ttl_seconds,
    )
    if (
        parent.status != "retryable" or parent.assistant_message_id is not None
        or datetime.now(UTC) >= expires_at
        or conversation is None or conversation.student_id != user_id
        or conversation.deleted_by_student_at is not None or conversation.is_archived or conversation.resolved
        or original is None
        or original.role != MessageRole.USER or original.delivery_status != "failed"
        or draft.conversation_id != original.conversation_id
        or draft.message.strip() != ("" if original.content == IMAGE_ONLY_MESSAGE_PLACEHOLDER else original.content.strip())
        or (not allow_implicit_image and draft.image_message_id != image_message_id)
        or (attachment is None and original.content == IMAGE_ONLY_MESSAGE_PLACEHOLDER)
        or db.scalar(select(Message.id).where(
            Message.conversation_id == original.conversation_id, Message.id > original.id,
        ).limit(1)) is not None
        or _assistant_message_for_turn(db, original.conversation_id, original.turn_index) is not None
        or db.scalar(select(ChatRequestAttempt.id).where(
            ChatRequestAttempt.previous_attempt_id == parent.id,
        ).limit(1)) is not None
        or db.scalar(select(LLMUsageEvent.id).where(
            LLMUsageEvent.user_id == user_id, LLMUsageEvent.request_id == request_id,
        ).limit(1)) is not None
    ):
        raise HTTPException(409, "原问题当前不能重试，请查看学习记录。")
    if attachment is not None:
        if attachment.owner_student_id != user_id:
            raise HTTPException(409, "原题图当前不可用，请查看学习记录。")
        path = chat_attachment_service.resolve_path(attachment.storage_key)
        try:
            if not path.is_file():
                raise FileNotFoundError(path)
            with path.open("rb") as image_file:
                digest = file_digest(image_file, "sha256").hexdigest()
        except OSError as exc:
            raise HTTPException(409, "原题图当前不可用，请查看学习记录。") from exc
        if digest != attachment.sha256:
            raise HTTPException(409, "原题图当前不可用，请查看学习记录。")
    return parent


def _original_retry_role(
    db: DbSession, user: User, parent: ChatRequestAttempt, request_id: str,
) -> tuple[ResolvedRoleSnapshot | None, str, int | None, str | None]:
    original = db.get(Message, parent.user_message_id)
    conversation = db.get(Conversation, original.conversation_id)
    revision_id = original.agent_role_revision_id
    role_id = None
    display_name = None
    if revision_id is None:
        # Older failed requests rely on their receipt for the original intent.
        replay = request_replay_service.load(user_id=user.id, request_id=request_id)
        if (
            replay and replay.request_id == request_id and replay.status == "accepted"
            and replay.conversation_id == original.conversation_id and replay.turn_index == original.turn_index
            and replay.subject == conversation.subject
        ):
            snapshot = snapshot_from_replay(replay.role_snapshot, None)
            if snapshot and snapshot.applied and snapshot.role_id and snapshot.revision_id:
                role_id, revision_id = snapshot.role_id, snapshot.revision_id
                display_name = snapshot.display_name
    if revision_id is not None:
        revision = agent_role_service.get_revision(db, revision_id)
        if revision is not None and (role_id is None or role_id == revision.role_id):
            role_id = revision.role_id
            role = db.get(AgentRole, role_id)
            if role:
                display_name = role.display_name
            current = agent_role_service.resolve(db, role_id, conversation.subject, user)
            if current.applied and current.revision_id == revision_id:
                return current, "available", role_id, display_name
        return None, "unavailable", role_id, display_name
    return None, "none", None, None


class _RetryRoleConflict(HTTPException):
    def __init__(self, status_name: str, role_id: int | None, display_name: str | None):
        unavailable = status_name == "unavailable"
        super().__init__(409, {
            "code": "chat_retry_role_unavailable" if unavailable else "chat_retry_role_mismatch",
            "message": "原答疑搭档已不可用，请确认后使用标准导师重试。" if unavailable else "重试需要使用原答疑搭档。",
            "original_role_id": role_id, "original_role_display_name": display_name,
            "role_retry_status": status_name,
        })


def _retry_original_model(db: DbSession, user_id: int, payload: ChatRequest, original: Message) -> str | None:
    if original.llm_model_key:
        return original.llm_model_key

    # Pre-upgrade turns only retained the resolved route in the replay fingerprint.
    replay = request_replay_service.load(user_id=user_id, request_id=payload.retry_of)
    if replay is None or replay.conversation_id != original.conversation_id or replay.turn_index != original.turn_index:
        return None
    candidates = [payload.llm_model] if payload.llm_model else db.scalars(
        chat_model_menu_query().with_only_columns(LLMModelConfig.model_key),
    ).all()
    for key in candidates:
        for conversation_id, edit_message_id in ((None, None), (original.conversation_id, None),
                                                  (original.conversation_id, original.id)):
            if replay.question_hash == request_replay_service.fingerprint(
                subject=replay.subject, question=original.content, conversation_id=conversation_id,
                image_sha256=original.attachment.sha256 if original.attachment else None,
                llm_model=key, requested_role_id=(replay.role_snapshot or {}).get("requested_role_id"),
                deep_reasoning=payload.deep_reasoning,
                edit_message_id=edit_message_id, explicit_model=payload.explicit_model,
            ):
                return key
    return None


def _retry_kind(value):
    kind = value.get("kind") if isinstance(value, dict) else getattr(value, "kind", None)
    return "teach_back" if kind == "teach_back" else "ordinary"


RetryDraft = Annotated[
    Annotated[ChatRetryCheck, Tag("ordinary")] | Annotated[TeachBackRetryCheck, Tag("teach_back")],
    Body(discriminator=Discriminator(_retry_kind)),
]


@router.post("/requests/{request_id}/retry-check")
def check_chat_retry(request_id: str, draft: RetryDraft, db: DbSession, current_user: CurrentUser):
    ensure_chat_allowed(current_user)
    if len(request_id) > 64:
        raise HTTPException(422, "Invalid chat request id")
    if isinstance(draft, TeachBackRetryCheck):
        if current_user.role != UserRole.STUDENT:
            raise teach_back.not_found()
        return teach_back.retry_check(db, current_user, request_id, draft)
    if teach_back.get_turn(db, current_user.id, request_id):
        raise teach_back.error(409, "request_conflict", "这条请求属于讲解记录。")
    parent = _retry_chat_parent(db, current_user.id, request_id, draft)
    _, role_status, role_id, display_name = _original_retry_role(db, current_user, parent, request_id)
    return {
        "user_message_id": parent.user_message_id, "original_role_id": role_id,
        "original_role_display_name": display_name, "role_retry_status": role_status,
    }


async def _verified_import(db, user, cid, request):
    if not link.context_row(db, cid):
        return None
    try:
        from backend.security import decode_token
        claims = decode_token(request.headers.get("authorization", "").partition(" ")[2])
        link.session_identity(db, user.id, claims)
        generation = request.headers.get("if-match", "").strip('"')
        return await link.checked_context(db, user.id, cid, generation=generation, asking=True)
    except IntegrationFault as exc:
        raise HTTPException(exc.status, exc.data) from None
    except ValueError:
        raise HTTPException(401, "请重新登录") from None


@router.post("/stream")
@router.post("/stream/retry")
async def stream_chat_endpoint(request: Request, db: DbSession, current_user: CurrentUser):
    ensure_chat_allowed(current_user)
    payload, image_upload = await _parse_stream_request_payload(request)
    if payload.request_id and teach_back.get_turn(db, current_user.id, payload.request_id):
        raise teach_back.error(409, "request_conflict", "这条请求属于讲解记录。")
    teach_back.guard_ordinary(db, payload.conversation_id)
    imported = None
    if payload.request_id:
        imported = await _verified_import(db, current_user, payload.conversation_id, request)
    if request.scope.get("path", "").endswith("/stream/retry") and not payload.retry_of:
        raise HTTPException(422, "重试需要原请求 ID。")
    if payload.retry_of and (
        not payload.request_id or payload.request_id == payload.retry_of or not payload.conversation_id
        or payload.conversation_id < 1 or payload.edit_message_id or image_upload
    ):
        raise HTTPException(422, "重试需要新请求 ID，并使用原问题和题图。")
    if not payload.retry_of and payload.retry_image_message_id is not None:
        raise HTTPException(422, "原题图引用仅可用于重试。")
    if payload.retry_without_role and (not payload.retry_of or payload.role_id is not None):
        raise HTTPException(422, "使用标准导师重试时请清除原搭档选择。")
    if not payload.request_id:
        return await stream_chat(payload, db, current_user, request, image_upload=image_upload)
    image_bytes = await image_upload.read() if image_upload else None
    # Keep legacy fingerprints stable, and distinguish an explicit null on a retry.
    implicit_retry_image = "retry_image_message_id" not in payload.model_fields_set
    excluded = set()
    if payload.question_input_origin is None:
        excluded.add("question_input_origin")
    if not payload.explicit_model:
        excluded.add("explicit_model")
    if payload.retry_of is None:
        excluded.update(("retry_of", "retry_image_message_id"))
    elif implicit_retry_image:
        excluded.add("retry_image_message_id")
    serialized = payload.model_dump_json(exclude=excluded)
    if imported:
        serialized += imported["nav_id"]
    fingerprint = sha256((serialized + (sha256(image_bytes).hexdigest() if image_bytes is not None else "")).encode()).hexdigest()
    bind = db.get_bind()
    user_id = current_user.id
    db.commit()  # The subscriber does not use this session after starting the job.
    background_request = _BackgroundRequest({**request.scope, "state": {}})

    async def produce():
        # Neither the request dependency session nor UploadFile may outlive HTTP.
        task_db = Session(bind=bind, expire_on_commit=False)
        task_image = UploadFile(
            BytesIO(image_bytes), filename=image_upload.filename, headers=image_upload.headers,
        ) if image_upload is not None else None
        try:
            with db_pool_scope("chat_prepare"):
                user = task_db.get(User, user_id)
                if user is None:
                    raise HTTPException(401, "用户不存在")
                existing = _chat_attempt(task_db, user_id, payload.request_id)
                attempt = None
                parent = None
                original_model = None
                if existing is None:
                    if payload.retry_of:
                        parent = _retry_chat_parent(
                            task_db, user_id, payload.retry_of,
                            ChatRetryCheck(
                                conversation_id=payload.conversation_id, message=payload.message,
                                image_message_id=payload.retry_image_message_id,
                            ),
                            allow_implicit_image=implicit_retry_image,
                        )
                    if parent:
                        locked_role, role_status, role_id, display_name = _original_retry_role(
                            task_db, user, parent, payload.retry_of,
                        )
                        if not payload.retry_without_role:
                            if role_status == "unavailable" or payload.role_id != role_id:
                                raise _RetryRoleConflict(role_status, role_id, display_name)
                            background_request.state.chat_retry_role = locked_role
                        original = task_db.get(Message, parent.user_message_id)
                        original_model = _retry_original_model(task_db, user_id, payload, original)
                        if payload.llm_model and payload.llm_model != original_model:
                            assignments = read_chat_assignments(task_db)
                            if not assignments.allows_student_model(payload.llm_model):
                                raise HTTPException(422, "当前模型未开放给学生，请重新选择答疑模型。")
                    attempt = ChatRequestAttempt(
                        user_id=user_id,
                        request_id_hash=sha256(payload.request_id.encode()).hexdigest(),
                        fingerprint=fingerprint,
                        previous_attempt_id=parent.id if parent else None,
                        status="running",
                    )
                    task_db.add(attempt)
                    try:
                        task_db.commit()
                    except IntegrityError:
                        task_db.rollback()
                        existing = _chat_attempt(task_db, user_id, payload.request_id)
                        if existing is None:
                            if parent is not None and task_db.scalar(select(ChatRequestAttempt.id).where(
                                ChatRequestAttempt.previous_attempt_id == parent.id,
                            ).limit(1)) is not None:
                                raise HTTPException(409, "这条请求已经发起重试，请查看学习记录。")
                            raise
                        attempt = None
                if existing is not None:
                    if existing.fingerprint != fingerprint:
                        raise HTTPException(409, "Request id already used with different payload")
                    response = _replay_persisted_chat(task_db, background_request, existing, payload.request_id)
                    if response is None:
                        raise HTTPException(409, {
                            "code": "chat_replay_unavailable", "message": "原请求已无法续接，请先查看学习记录。",
                        })
                else:
                    chat_payload = payload
                    if parent:
                        chat_payload = payload.model_copy(update={
                            "edit_message_id": parent.user_message_id,
                            "llm_model": payload.llm_model or original_model,
                        })
                        background_request.state.chat_original_retry_model = original_model
                    background_request.state.chat_attempt = attempt
                    try:
                        response = await stream_chat(
                            chat_payload, task_db, user, background_request, image_upload=task_image,
                        )
                    except HTTPException as exc:
                        # Only the early queue check can certify that no turn, model call
                        # or reservation was made. A late queue error keeps its attempt.
                        if isinstance(exc, (_ChatQueueAdmissionRefused, _RetryRoleConflict)):
                            task_db.delete(attempt)
                        else:
                            attempt.status = "failed"
                        task_db.commit()
                        raise
        except BaseException:
            task_db.close()
            if task_image:
                await task_image.close()
            raise
        original_iterator = response.body_iterator

        async def consume():
            failure_frame = None
            try:
                while True:
                    with db_pool_scope("chat_stream"):
                        frame = await anext(original_iterator, None)
                    if frame is None:
                        if attempt is not None:
                            attempt.status = getattr(background_request.state, "chat_terminal_status", attempt.status)
                            task_db.commit()
                        if failure_frame is not None:
                            data = json.loads(failure_frame.split("data: ", 1)[1])
                            data["retry_allowed"] = bool(attempt is not None and attempt.status == "retryable")
                            yield _sse_event("error", data)
                        break
                    if (
                        attempt is not None and isinstance(frame, str) and frame.startswith("event: error\n")
                        and getattr(background_request.state, "chat_resend_allowed", False)
                    ):
                        failure_frame = frame
                        continue
                    yield frame
            finally:
                try:
                    with db_pool_scope("chat_stream"):
                        await original_iterator.aclose()
                finally:
                    task_db.close()
                    if task_image:
                        await task_image.close()

        response.body_iterator = consume()
        return response

    job = background_chat_service.start(user_id, payload.request_id, fingerprint, produce)
    if job.request_state is None:
        job.request_state = background_request.state
    transaction_open = "yes" if db.in_transaction() else "no"
    with chat_background_ready_wait_seconds.labels(request_transaction_open=transaction_open).time():
        await asyncio.shield(job.ready)
    return StreamingResponse(job.subscribe(), media_type="text/event-stream")


class _BackgroundRequest(Request):
    async def is_disconnected(self) -> bool:
        return False


@router.get("/stream/{request_id}")
async def resume_chat_request(request_id: str, request: Request, db: DbSession, current_user: CurrentUser):
    ensure_chat_allowed(current_user)
    if turn := teach_back.get_turn(db, current_user.id, request_id):
        if current_user.role != UserRole.STUDENT:
            raise teach_back.not_found()
        return await teach_back_stream.replay(current_user.id, request_id, turn.attempt_id)
    attempt = _chat_attempt(db, current_user.id, request_id)
    if attempt and attempt.user_message_id:
        message = db.get(Message, attempt.user_message_id)
        if message:
            await _verified_import(db, current_user, message.conversation_id, request)
    try:
        job = background_chat_service.get(current_user.id, request_id)
    except HTTPException as exc:
        attempt = _chat_attempt(db, current_user.id, request_id)
        if attempt is not None:
            response = _replay_persisted_chat(db, request, attempt, request_id)
            if response is not None:
                return response
            if attempt.status != "completed":
                raise exc
        replay = request_replay_service.load(user_id=current_user.id, request_id=request_id)
        conversation = db.scalar(select(Conversation).where(
            Conversation.id == replay.conversation_id,
            Conversation.student_id == current_user.id,
            Conversation.deleted_by_student_at.is_(None),
        )) if replay and replay.status == "completed" else None
        if conversation is None:
            raise exc
        await _verified_import(db, current_user, conversation.id, request)
        return StreamingResponse(_instant_stream(
            conversation_id=conversation.id,
            guidance_stage=replay.guidance_stage or conversation.guidance_stage.value,
            content=replay.final_content,
            request=request,
            assets=list(replay.assets or []),
            suggested_replies=list(replay.suggested_replies or []),
            role_snapshot=snapshot_from_replay(replay.role_snapshot, None) or ResolvedRoleSnapshot.none(None),
        ), media_type="text/event-stream")
    await asyncio.shield(job.ready)
    return StreamingResponse(job.subscribe(), media_type="text/event-stream")


@router.delete("/requests/{request_id}")
async def stop_chat_request(request_id: str, db: DbSession, current_user: CurrentUser):
    if len(request_id) > 64:
        raise HTTPException(422, "Invalid chat request id")
    if turn := teach_back.get_turn(db, current_user.id, request_id):
        if current_user.role != UserRole.STUDENT:
            raise teach_back.not_found()
        with teach_back.immediate(db):
            turn = teach_back.get_turn(db, current_user.id, request_id)
            state = db.get(TeachBackState, turn.conversation_id)
            if state.pending_attempt_id == turn.attempt_id:
                teach_back.leave(db, state, ordinary=False)
            attempt_id, conversation_id, phase = turn.attempt_id, turn.conversation_id, turn.phase
        job = None
        if phase != "settling":
            with suppress(HTTPException):
                job = background_chat_service.get(current_user.id, request_id)
                await background_chat_service.stop(current_user.id, request_id)
        teach_back_stream.release_cancelled(attempt_id)
        teach_back_stream.recover_settlement(attempt_id)
        pending = db.get(TeachBackTurn, attempt_id, populate_existing=True).phase != "finished"
        return {
            "stopped": not pending or bool(job and job.finished_at is not None), "pending": pending,
            "editable": False, "message_id": None, "conversation_id": conversation_id,
        }
    job = await background_chat_service.stop(current_user.id, request_id)
    message_id = getattr(job.request_state, "chat_user_message_id", None) if job else None
    message = db.get(Message, message_id) if message_id else None
    if message is None:
        attempt = _chat_attempt(db, current_user.id, request_id)
        if attempt is not None:
            return {"stopped": attempt.status != "running", "editable": False, "message_id": None, "conversation_id": None}
        replay = request_replay_service.load(user_id=current_user.id, request_id=request_id)
        return {"stopped": True, "editable": replay is None, "message_id": None, "conversation_id": None}
    editable = (
        message.delivery_status == "cancelled"
        and _assistant_message_for_turn(db, message.conversation_id, message.turn_index) is None
    )
    if editable:
        request_replay_service.forget(user_id=current_user.id, request_id=request_id)
    return {
        "stopped": True,
        "editable": editable,
        "message_id": message.id,
        "conversation_id": message.conversation_id,
    }


@router.post("/{conversation_id}/teach-back", response_model=TeachBackSummary)
def teach_back_control(
        conversation_id: int,
    payload: Annotated[TeachBackStart | TeachBackExit, Discriminator("action")],
    db: DbSession, current_user: CurrentStudent,
) -> TeachBackSummary:
    summary, cancelled = teach_back.control(db, current_user, conversation_id, payload)
    if cancelled:
        teach_back_stream.release_cancelled(cancelled)
        teach_back_stream.recover_settlement(cancelled)
    if summary is None:
        raise teach_back.not_found()
    return summary


@router.post("/stream/teach-back/{conversation_id}")
async def stream_teach_back(
    conversation_id: int, payload: TeachBackSend, db: DbSession, current_user: CurrentStudent,
):
    ensure_chat_allowed(current_user)
    if reason := GuardContext().reason(payload.message):
        raise teach_back.error(422, "teach_back_invalid", REFUSALS[reason])
    admitted = teach_back.admit(db, current_user, conversation_id, payload)
    if not admitted.is_new:
        return await teach_back_stream.replay(current_user.id, payload.request_id, admitted.attempt_id)
    try:
        job = background_chat_service.start(
            current_user.id, payload.request_id,
            db.get(ChatRequestAttempt, admitted.attempt_id).fingerprint,
            lambda: teach_back_stream.produce(admitted.attempt_id),
        )
    except HTTPException:
        teach_back_stream._failed_before_provider(admitted.attempt_id, "chat_queue_admission_refused")
        raise
    await asyncio.shield(job.ready)
    return teach_back_stream.subscribe(current_user.id, payload.request_id, job)


async def _await_image_understanding(request: Request, **kwargs) -> ImageUnderstandingResult:
    task = asyncio.create_task(chat_image_understanding_service.understand(**kwargs))
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=0.2)
            if await request.is_disconnected():
                raise HTTPException(status_code=499, detail="请求已取消")
            if done:
                return task.result()
    finally:
        if not task.done():
            task.cancel()
        with CancelScope(shield=True):
            with suppress(asyncio.CancelledError, Exception):
                await task


class _ChatQueueAdmissionRefused(HTTPException):
    def __init__(self) -> None:
        super().__init__(503, {
            "code": "chat_queue_admission_refused",
            "message": "当前排队人数较多，请稍后重试",
        })


async def _stream_chat(
    payload: ChatRequest,
    db: DbSession,
    current_user: CurrentUser,
    request: Request,
    *,
    image_upload: UploadFile | None = None,
):
    if not is_valid_subject(payload.subject):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unsupported subject")
    ensure_chat_allowed(current_user)
    imported = await _verified_import(db, current_user, payload.conversation_id, request)
    if imported and (image_upload or payload.subject != "物理"):
        raise HTTPException(409, "带题会话请用文字追问，其他问题请开启新会话。")
    started = perf_counter()
    profile_started = None
    profile_origin = None
    if current_user.role == UserRole.STUDENT and not imported:
        with question_profile_collector.isolated_chat_hook():
            if question_profile_collector.admits(current_user.id, current_user.classroom_id):
                profile_started = datetime.now(UTC).replace(tzinfo=None)
                if payload.question_input_origin and not payload.retry_of:
                    profile_origin = (payload.question_input_origin.assistant_message_id, payload.question_input_origin.option_index)
    chat_request_total.inc()
    has_image_turn = image_upload is not None
    chat_attempt = getattr(request.state, "chat_attempt", None)
    if payload.explicit_model and not (payload.llm_model or "").strip():
        raise HTTPException(422, "手选答疑需要指定模型。")
    selected_model_key = _chat_model_key_or_422(payload.llm_model)
    if payload.deep_reasoning and not llm_service.supports_deep_reasoning(selected_model_key):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="当前模型不支持手动深度推理，请切换模型或关闭深度推理")
    selected_model_config = db.scalar(
        select(LLMModelConfig)
        .options(selectinload(LLMModelConfig.quota_policy), selectinload(LLMModelConfig.provider_account))
        .where(LLMModelConfig.model_key == selected_model_key, LLMModelConfig.is_enabled.is_(True))
    )
    edited_message: Message | None = None
    conversation: Conversation | None = None
    if payload.edit_message_id:
        if not payload.conversation_id or image_upload is not None:
            raise HTTPException(422, "编辑已发送的问题时会保留原图")
        conversation = _ensure_conversation(db, current_user.id, payload)
        edited_message = db.get(Message, payload.edit_message_id)
        if (
            edited_message is None
            or edited_message.conversation_id != conversation.id
            or edited_message.role != MessageRole.USER
        ):
            raise HTTPException(409, "只能编辑当前对话中最后一条已停止且未收到回复的问题")
        has_image_turn = edited_message.attachment is not None

    image_content: bytes | None = None
    stored_attachment: StoredChatAttachment | None = None
    attachment_record: ChatMessageAttachment | None = None
    persisted_user_message: Message | None = None
    image_understanding: ImageUnderstandingResult | None = None
    user_message_content = _normalize_chat_message_content(payload.message, has_attachment=has_image_turn)
    image_sha256: str | None = None

    if edited_message is not None and edited_message.attachment is not None:
        image_content = chat_attachment_service.resolve_path(edited_message.attachment.storage_key).read_bytes()
        image_sha256 = edited_message.attachment.sha256
        if payload.retry_of and sha256(image_content).hexdigest() != image_sha256:
            raise HTTPException(409, "原题图当前不可用，请查看学习记录。")
    elif image_upload is not None:
        image_content = await image_upload.read()
        image_sha256 = sha256(image_content or b"").hexdigest()
    request_fingerprint = request_replay_service.fingerprint(
        subject=payload.subject,
        question=user_message_content,
        conversation_id=payload.conversation_id,
        image_sha256=image_sha256,
        llm_model=selected_model_key,
        requested_role_id=payload.role_id,
        deep_reasoning=payload.deep_reasoning,
        edit_message_id=payload.edit_message_id,
        explicit_model=payload.explicit_model,
        question_input_origin=payload.question_input_origin.model_dump() if payload.question_input_origin else None,
        retry_without_role=payload.retry_without_role,
    )

    replay_state = request_replay_service.load(user_id=current_user.id, request_id=payload.request_id)
    if replay_state and replay_state.question_hash != request_fingerprint:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Request id already used with different payload")

    if replay_state:
        conversation = db.scalar(
            select(Conversation)
            .options(_message_load_option())
            .where(
                Conversation.id == replay_state.conversation_id,
                Conversation.student_id == current_user.id,
                Conversation.deleted_by_student_at.is_(None),
            )
        )
        if conversation is not None and replay_state.status == "completed" and replay_state.final_content:
            request.state.topic_audit["_exit_kind"] = "completed_replay"
            completed_role = snapshot_from_replay(replay_state.role_snapshot, payload.role_id) or ResolvedRoleSnapshot.none(
                payload.role_id
            )
            return StreamingResponse(
                _instant_stream(
                    conversation_id=conversation.id,
                    guidance_stage=replay_state.guidance_stage or conversation.guidance_stage.value,
                    content=replay_state.final_content,
                    request=request,
                    assets=list(replay_state.assets or []),
                    suggested_replies=list(replay_state.suggested_replies or []),
                    role_snapshot=completed_role,
                ),
                media_type="text/event-stream",
            )

    if isinstance(request, _BackgroundRequest) and payload.request_id:
        # A live job handles duplicate POSTs before reaching this point. Once that
        # job is gone, an accepted receipt cannot distinguish active, interrupted
        # and failed work. The turn index can have been reused by a newer attempt.
        # Do not generate again or infer the original answer from that index.
        if replay_state or db.scalar(
            select(LLMUsageEvent.id).where(
                LLMUsageEvent.user_id == current_user.id,
                LLMUsageEvent.request_id == payload.request_id,
            ).limit(1)
        ) is not None:
            request.state.topic_audit["_exit_kind"] = "replay_unavailable"
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "chat_replay_unavailable", "message": "原请求已无法续接，请先查看学习记录。"},
            )
    if replay_state and conversation is None:
        replay_state = None

    assignments = read_chat_assignments(db)
    original_model_retry = (
        payload.retry_of and chat_attempt and chat_attempt.previous_attempt_id
        and getattr(request.state, "chat_original_retry_model", None) == selected_model_key
    )
    if not original_model_retry and not assignments.allows_student_model(selected_model_key):
        raise HTTPException(422, "当前模型未开放给学生，请重新选择答疑模型。")

    # Reattaching to a completed request consumes no model capacity or quota.
    if selected_model_config is not None:
        quota_preflight = llm_quota_service.preflight(
            user=current_user,
            model_config=selected_model_config,
            prompt_text=payload.message,
        )
        if quota_preflight is not None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE
                if quota_preflight.code == "llm_quota_unavailable" else status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": quota_preflight.code,
                    "message": quota_preflight.message,
                    "model_key": quota_preflight.model_key,
                    "billing_mode": quota_preflight.billing_mode,
                    "reset_hint": quota_preflight.reset_hint,
                },
            )
    try:
        queue_service.ensure_available()
    except QueueFullError as exc:
        raise _ChatQueueAdmissionRefused() from exc

    if conversation is None and payload.conversation_id:
        conversation = _ensure_conversation(db, current_user.id, payload)
        payload.subject = conversation.subject

    if edited_message is not None and not replay_state and (
        edited_message.delivery_status != ("failed" if payload.retry_of else "cancelled")
        or not conversation.messages
        or conversation.messages[-1].id != edited_message.id
        or _assistant_message_for_turn(db, conversation.id, edited_message.turn_index) is not None
    ):
        raise HTTPException(
            409, "原问题当前不能重试，请查看学习记录。" if payload.retry_of
            else "只能编辑当前对话中最后一条已停止且未收到回复的问题",
        )

    _ensure_subject_enabled(db, conversation.subject if conversation is not None else payload.subject)
    role_started = perf_counter()
    try:
        role_snapshot = agent_role_service.resolve(db, payload.role_id, payload.subject, current_user)
    finally:
        chat_role_resolution_seconds.observe(perf_counter() - role_started)
    locked_role = getattr(request.state, "chat_retry_role", None)
    if locked_role and role_snapshot.revision_id != locked_role.revision_id:
        raise _RetryRoleConflict("unavailable", locked_role.role_id, locked_role.display_name)
    chat_role_request_total.labels(status=role_snapshot.status).inc()

    # 会话学科以服务端记录为准，客户端不能逐轮切换以绕过学科规则。
    if conversation is not None:
        payload.subject = conversation.subject
        request.state.chat_conversation_id = conversation.id

    if replay_state:
        user_turn_index = replay_state.turn_index
        history_pairs = _history_pairs_before_turn(conversation, user_turn_index)
        replayed_user_message = _user_message_for_turn(db, conversation.id, user_turn_index)
        attachment_record = replayed_user_message.attachment if replayed_user_message else None
        if attachment_record:
            image_content = chat_attachment_service.resolve_path(attachment_record.storage_key).read_bytes()
            has_image_turn = True
        existing_assistant = _assistant_message_for_turn(db, conversation.id, user_turn_index)
        if existing_assistant:
            request.state.topic_audit["_exit_kind"] = "existing_reply"
            role_snapshot = snapshot_from_persisted_message(existing_assistant)
            if payload.request_id:
                request_replay_service.mark_completed(
                    user_id=current_user.id,
                    request_id=payload.request_id,
                    question_hash=request_fingerprint,
                    conversation_id=conversation.id,
                    turn_index=user_turn_index,
                    subject=conversation.subject,
                    guidance_stage=existing_assistant.guidance_stage,
                    final_content=existing_assistant.content,
                    assets=list(existing_assistant.assets or []),
                    suggested_replies=list(existing_assistant.suggested_replies or []),
                    role_snapshot=role_snapshot.replay_snapshot(),
                )
            return StreamingResponse(
                _instant_stream(
                    conversation_id=conversation.id,
                    guidance_stage=existing_assistant.guidance_stage.value,
                    content=existing_assistant.content,
                    request=request,
                    assets=list(existing_assistant.assets or []),
                    suggested_replies=list(existing_assistant.suggested_replies or []),
                    role_snapshot=role_snapshot,
                ),
                media_type="text/event-stream",
            )
    else:
        history_pairs = [
            (message.role.value, message.content)
            for message in conversation.messages
            if message.delivery_status == "completed"
        ] if conversation is not None else []
        user_turn_index = len([
            message for message in conversation.messages
            if message.role == MessageRole.USER and message.delivery_status == "completed"
        ]) + 1 if conversation is not None else 1
        if image_upload is not None:
            stored_attachment = chat_attachment_service.save_bytes(
                content=image_content or b"",
                filename=image_upload.filename or "chat-image.png",
                content_type=image_upload.content_type,
                student_id=current_user.id,
                # 新会话先使用临时目录，校验通过后再归入正式会话目录。
                conversation_id=conversation.id if conversation is not None else 0,
            )
            if conversation is None:
                request.state.chat_pending_attachment_key = stored_attachment.storage_key
        if conversation is not None:
            persisted_user_message, attachment_record = _persist_user_turn(
                db,
                conversation=conversation,
                student_id=current_user.id,
                content=user_message_content,
                model_key=selected_model_key,
                role_revision_id=role_snapshot.revision_id if role_snapshot.applied else None,
                turn_index=user_turn_index,
                stored_attachment=stored_attachment,
                edited_message=edited_message,
                attempt=chat_attempt,
            )
            request.state.chat_user_message_id = persisted_user_message.id
            if payload.request_id:
                request_replay_service.remember_request(
                    user_id=current_user.id,
                    request_id=payload.request_id,
                    question_hash=request_fingerprint,
                    conversation_id=conversation.id,
                    turn_index=user_turn_index,
                    subject=payload.subject,
                    role_snapshot=role_snapshot.replay_snapshot(),
                )

    request.state.chat_user_turn_index = user_turn_index
    if replay_state and replayed_user_message is not None:
        request.state.chat_user_message_id = replayed_user_message.id
    # Run before vision, cached approvals, practice exceptions and generation.
    # Account for guard time in the topic audit, excluding the vision call.
    guard_started = perf_counter()
    guard = _guard_context(
        conversation.messages if conversation is not None else [],
        before_turn=user_turn_index, current_id=getattr(request.state, "chat_user_message_id", None),
    )
    veto = guard.reason(payload.message)
    if not veto and role_snapshot.applied and role_input_bypassed(payload.message):
        veto = "role_teacher_authority"
    guard_elapsed = perf_counter() - guard_started
    image_models = None
    if not veto and has_image_turn and image_content and (stored_attachment or attachment_record):
        image_storage_key = stored_attachment.storage_key if stored_attachment else attachment_record.storage_key
        image_mime_type = stored_attachment.mime_type if stored_attachment else attachment_record.mime_type
        task_context = ""
        if payload.subject in DIRECT_IMAGE_SUBJECT_GUIDANCE and len(payload.message.strip()) < 12:
            task_context = "\n".join(f"{role}: {text[:300]}" for role, text in history_pairs[-2:])
        db.commit()  # Avoid holding a connection across the vision provider call.
        image_understanding_started = perf_counter()
        try:
            with trace_first_question(conversation is None) as image_models:
                image_understanding = await _await_image_understanding(
                    request,
                    image_bytes=image_content,
                    mime_type=image_mime_type,
                    subject=payload.subject,
                    user_text=payload.message,
                    model_key=selected_model_key,
                    image_path=str(chat_attachment_service.resolve_path(image_storage_key)),
                    attachment_id=attachment_record.id if attachment_record else None,
                    **({"task_context": task_context} if task_context else {}),
                )
        finally:
            chat_image_understanding_seconds.observe(perf_counter() - image_understanding_started)
        if image_understanding.source == "failed":
            if attachment_record:
                attachment_record.ocr_status = "failed"
                db.add(attachment_record)
                db.commit()
            raise HTTPException(status_code=502, detail={
                "code": "image_recognition_failed",
                "message": "图片识别失败，请联系管理员老师或稍后再试。",
            })
        if attachment_record:
            attachment_record.ocr_status = {
                "paddleocr": "paddleocr",
                "ocr": "llm_ocr",
                "multimodal": "multimodal_fallback",
                "off_topic": "off_topic",
                "failed": "failed",
            }.get(image_understanding.source, "pending")
            attachment_record.ocr_confidence = image_understanding.ocr_confidence_value
            attachment_record.understanding_json = image_context_record(image_understanding)
            db.add(attachment_record)
            db.commit()

    if not veto and not has_image_turn and conversation is not None:
        previous_user, previous_reply = _latest_topic_turn(conversation.messages, before_turn=user_turn_index)
        previous_attachment = previous_user.attachment if previous_user is not None and previous_reply is not None else None
        if previous_attachment is not None and payload.subject in DIRECT_IMAGE_SUBJECT_GUIDANCE:
            try:
                record = json.loads(previous_attachment.understanding_json or "{}")
                context = record.get("_chat_context", {}) if isinstance(record, dict) else {}
            except (TypeError, ValueError):
                context = {}
            requested = re.match(r"^\s*第?([0-9]{1,3})(?:\s*题|\s*$)", payload.message)
            choices = context.get("target_choices") if isinstance(context, dict) else None
            if (
                isinstance(context, dict) and context.get("task_status") == "target_unclear"
                and isinstance(choices, list) and requested and (not choices or int(requested[1]) in choices)
            ):
                try:
                    path = chat_attachment_service.resolve_path(previous_attachment.storage_key)
                    recovered = await _await_image_understanding(
                        request, image_bytes=path.read_bytes(), mime_type=previous_attachment.mime_type,
                        subject=payload.subject, user_text=payload.message, model_key=selected_model_key,
                        image_path=str(path), attachment_id=previous_attachment.id,
                    )
                    if recovered.source == "failed":
                        raise HTTPException(502, "暂时无法重新读取原图，请重试这条消息。")
                    image_understanding = recovered
                except OSError:
                    logger.warning("Clarification image no longer available for attachment %s", previous_attachment.id)

    filter_question = _build_filter_question(payload_message=payload.message, understanding=image_understanding)
    if image_understanding is not None and not veto:
        guard_started = perf_counter()
        # A summary can omit a request that was visible in the original OCR.
        for text in dict.fromkeys((
            filter_question, image_understanding.ocr_raw_text, image_understanding.prompt_summary,
            image_understanding.question_text,
        )):
            if text and (veto := guard.reason(text) or (
                "role_teacher_authority" if role_snapshot.applied and role_input_bypassed(text) else None
            )):
                break
        guard_elapsed += perf_counter() - guard_started
    short_circuit_image = not veto and _should_short_circuit_image_turn(
        payload_message=payload.message,
        understanding=image_understanding,
    )
    # Keep a recognizable question and its image after topic verification
    # so a clarification can be answered without submitting the whole question again.
    clarify_direct_image = bool(
        short_circuit_image and payload.subject in DIRECT_IMAGE_SUBJECT_GUIDANCE and image_understanding
        and image_understanding.is_academic and (image_understanding.filter_text or payload.message.strip())
    )
    if short_circuit_image and not clarify_direct_image:
        bypassed_role = role_snapshot.bypassed()
        request.state.topic_audit["_exit_kind"] = "image_short_circuit"
        short_circuit_text = _build_short_circuit_reply(payload.subject, image_understanding)
        # 图片与学科无关属于拒绝，不是答疑回合：学生历史里不应留下这一问一答。
        # 图片看不清（is_academic 为真）是正常的引导提示，仍然保留。
        blocked_turn = not (image_understanding and image_understanding.is_academic)
        turn_blocked_status = BLOCKED_DELIVERY_STATUS if blocked_turn else "completed"
        turn_guidance_stage = conversation.guidance_stage if conversation is not None else GuidanceStage.INITIAL
        if blocked_turn and conversation is None:
            log_first_refusal(
                db, student=current_user, subject=payload.subject,
                question=filter_question or image_understanding.prompt_summary or IMAGE_ONLY_MESSAGE_PLACEHOLDER,
                reason="image_off_topic", has_image=True,
                models={"source": "image", **(image_models or {})},
            )
        if blocked_turn and persisted_user_message is not None:
            _mark_turn_blocked(db, persisted_user_message, block_reason="image_off_topic")
        if conversation is not None:
            existing_assistant = _assistant_message_for_turn(db, conversation.id, user_turn_index)
            if not existing_assistant:
                assistant_message = Message(
                    conversation_id=conversation.id,
                    role=MessageRole.ASSISTANT,
                    content=short_circuit_text,
                    delivery_status=turn_blocked_status,
                    turn_index=user_turn_index,
                    guidance_stage=turn_guidance_stage,
                    llm_model_key=selected_model_key,
                )
                db.add(assistant_message)
                if chat_attempt is not None:
                    db.flush()
                    chat_attempt.assistant_message_id = assistant_message.id
                db.commit()
                guidance_stage_total.labels(stage=turn_guidance_stage.value).inc()
            if payload.request_id:
                request_replay_service.mark_completed(
                    user_id=current_user.id,
                    request_id=payload.request_id,
                    question_hash=request_fingerprint,
                    conversation_id=conversation.id,
                    turn_index=user_turn_index,
                    subject=payload.subject,
                    guidance_stage=turn_guidance_stage,
                    final_content=short_circuit_text,
                    role_snapshot=bypassed_role.replay_snapshot(),
                )
        return StreamingResponse(
            _instant_stream(
                conversation_id=conversation.id if conversation is not None else None,
                guidance_stage=turn_guidance_stage.value,
                content=short_circuit_text,
                request=request,
                role_snapshot=bypassed_role,
            ),
            media_type="text/event-stream",
        )

    practice_review_turn = bool(
        not imported
        and conversation is not None
        and conversation.active_practice
        and _looks_like_answer_submission(payload.message)
    )
    if imported and not filter_service.is_question_blocked(filter_question, "物理") and (
        filter_service.is_contextual_followup(filter_question) or socratic_service.HELP_REQUEST.fullmatch(filter_question)
        or re.fullmatch(r"[A-Fa-f]{1,6}|为什么[？?]?", filter_question.strip())
    ):
        filter_question = "高中物理题的已知条件和研究对象：" + filter_question
    contextual_gate = get_settings().topic_contextual_followup_enabled
    latest_topic_turn = (
        _latest_topic_turn(conversation.messages, before_turn=user_turn_index)
        if contextual_gate and conversation is not None else (None, None)
    )
    request.state.chat_conversation_created_at = conversation.created_at.isoformat() if conversation is not None else None
    topic_started = perf_counter() - guard_elapsed
    with capture_topic_context() as audit_context, trace_first_question(True) as audit_models:
        decision = FilterDecision(False, veto) if veto else await _check_chat_question(
            filter_question,
            (image_understanding.suggested_subject if clarify_direct_image and image_understanding else None)
            or payload.subject,
            history_pairs=history_pairs,
            has_image_turn=has_image_turn or image_understanding is not None,
            model_key=selected_model_key,
            latest_topic_turn=latest_topic_turn if contextual_gate else None,
        )
    if (
        not decision.allowed
        and decision.reason == "subject_not_recognized"
        and practice_review_turn
    ):
        decision = FilterDecision(True, "practice_answer_submission", payload.subject)
    log_topic_decision(
        subject=payload.subject, question=filter_question,
        allowed=decision.allowed, reason=decision.reason or "",
        models=audit_models, started=topic_started,
        request_id=payload.request_id, user_id=current_user.id,
        conversation_id=conversation.id if conversation is not None else None,
        has_image=has_image_turn,
        attempt=request.state.topic_audit,
        context={"history": [list(pair) for pair in history_pairs[-4:]], **audit_context},
        redactor=lambda text: _redacted_question(text, current_user, max_chars=6000),
        rules=filter_service.audit_snapshot(),
    )
    if decision.reason == "topic_classifier_unavailable":
        if payload.request_id:
            request_replay_service.forget(user_id=current_user.id, request_id=payload.request_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "topic_classifier_unavailable",
                "message": (
                    "学科识别服务暂时繁忙，暂未完成判断（不是你的题目不合规）。"
                    "你的内容已保留在输入框，不扣今日次数，请稍后重新发送。"
                ),
            },
        )
    if not decision.allowed:
        bypassed_role = role_snapshot.bypassed()
        filter_blocked_total.inc()
        refusal = (
            "作业、分数和班级通知请以学校或任课老师的安排为准。"
            if decision.reason == "role_teacher_authority" else REFUSALS.get(decision.reason, filter_service.refusal_text)
        )
        # 拒绝不是答疑回合：这一问一答对学生历史隐藏（数据库与审计仍保留）。
        if conversation is None:
            log_first_refusal(
                db, student=current_user, subject=payload.subject, question=filter_question,
                reason=decision.reason, has_image=has_image_turn, rule_id=decision.rule_id,
                models={**(image_models or {}), **(audit_models or {})},
            )
        if persisted_user_message is not None:
            _mark_turn_blocked(db, persisted_user_message, block_reason=decision.reason or "topic_blocked")
        turn_guidance_stage = conversation.guidance_stage if conversation is not None else GuidanceStage.INITIAL
        if conversation is not None:
            existing_assistant = _assistant_message_for_turn(db, conversation.id, user_turn_index)
            if not existing_assistant:
                assistant_message = Message(
                    conversation_id=conversation.id,
                    role=MessageRole.ASSISTANT,
                    content=refusal,
                    delivery_status=BLOCKED_DELIVERY_STATUS,
                    turn_index=user_turn_index,
                    guidance_stage=turn_guidance_stage,
                    llm_model_key=selected_model_key,
                )
                db.add(assistant_message)
                if chat_attempt is not None:
                    db.flush()
                    chat_attempt.assistant_message_id = assistant_message.id
                db.commit()
                guidance_stage_total.labels(stage=turn_guidance_stage.value).inc()
            if payload.request_id:
                request_replay_service.mark_completed(
                    user_id=current_user.id,
                    request_id=payload.request_id,
                    question_hash=request_fingerprint,
                    conversation_id=conversation.id,
                    turn_index=user_turn_index,
                    subject=payload.subject,
                    guidance_stage=turn_guidance_stage,
                    final_content=refusal,
                    role_snapshot=bypassed_role.replay_snapshot(),
                )
        return StreamingResponse(
            _instant_stream(
                conversation_id=conversation.id if conversation is not None else None,
                guidance_stage=turn_guidance_stage.value,
                content=refusal,
                request=request,
                role_snapshot=bypassed_role,
            ),
            media_type="text/event-stream",
        )

    # 首次提问只有在图片识别和话题校验全部通过后才创建会话并占用名额。
    if conversation is None:
        conversation = _ensure_conversation(db, current_user.id, payload)
        request.state.chat_conversation_id = conversation.id
        if stored_attachment:
            pending_storage_key = stored_attachment.storage_key
            stored_attachment = chat_attachment_service.save_bytes(
                content=image_content or b"",
                filename=image_upload.filename or "chat-image.png",
                content_type=image_upload.content_type,
                student_id=current_user.id,
                conversation_id=conversation.id,
            )
            chat_attachment_service.delete(pending_storage_key)
            request.state.chat_pending_attachment_key = None
        persisted_user_message, attachment_record = _persist_user_turn(
            db,
            conversation=conversation,
            student_id=current_user.id,
            content=user_message_content,
            model_key=selected_model_key,
            role_revision_id=role_snapshot.revision_id if role_snapshot.applied else None,
            turn_index=user_turn_index,
            stored_attachment=stored_attachment,
            attempt=chat_attempt,
        )
        request.state.chat_user_message_id = persisted_user_message.id
        if attachment_record and image_understanding:
            attachment_record.ocr_status = {
                "paddleocr": "paddleocr",
                "ocr": "llm_ocr",
                "multimodal": "multimodal_fallback",
                "off_topic": "off_topic",
                "failed": "failed",
            }.get(image_understanding.source, "pending")
            attachment_record.ocr_confidence = image_understanding.ocr_confidence_value
            attachment_record.understanding_json = image_context_record(image_understanding)
            db.add(attachment_record)
            db.commit()
        if payload.request_id:
            request_replay_service.remember_request(
                user_id=current_user.id,
                request_id=payload.request_id,
                question_hash=request_fingerprint,
                conversation_id=conversation.id,
                turn_index=user_turn_index,
                subject=payload.subject,
                role_snapshot=role_snapshot.replay_snapshot(),
            )

    request.state.chat_conversation_created_at = conversation.created_at.isoformat()
    verified_message = persisted_user_message or (replayed_user_message if replay_state else None)
    topic_source = {
        "topic_verified": "llm",
        "topic_model_academic": "laya",
        "verified_context_followup": "verified_followup",
    }.get(decision.reason)
    if topic_source is not None and verified_message is not None:
        try:
            store.set(_topic_verification_key(verified_message), topic_source, ttl_seconds=TOPIC_VERIFIED_TTL_SECONDS)
        except Exception:
            logger.warning("topic_followup_verification_cache_unavailable")

    subject = decision.subject or payload.subject
    if clarify_direct_image:
        request.state.topic_audit["_exit_kind"] = "image_short_circuit"
        return _complete_early_special_response(
            db,
            conversation=conversation,
            user_turn_index=user_turn_index,
            current_user=current_user,
            payload=payload,
            request=request,
            request_fingerprint=request_fingerprint,
            subject=subject,
            guidance_stage=conversation.guidance_stage,
            selected_model_key=selected_model_key,
            response_text=_build_short_circuit_reply(payload.subject, image_understanding),
            role_snapshot=role_snapshot,
            incentive_params={"enabled": False},
        )
    prompt_question = _build_prompt_question(payload_message=payload.message, subject=subject, understanding=image_understanding)
    # Only explicit task changes reset teaching history. Moderation still sees the full conversation.
    first_turn = 0
    if socratic_service.starts_new_task(prompt_question):
        history_pairs = []
        first_turn = user_turn_index
    elif conversation is not None:
        first_turn = max((
            m.turn_index for m in conversation.messages
            if m.role == MessageRole.USER and m.delivery_status == "completed"
            and m.turn_index < user_turn_index and socratic_service.starts_new_task(m.content)
        ), default=0)
        if first_turn:
            history_pairs = [
                (m.role.value, m.content) for m in conversation.messages
                if first_turn <= m.turn_index < user_turn_index and m.delivery_status == "completed"
            ]
    followup_context = (
        None
        if has_image_turn or practice_review_turn or (contextual_gate and not latest_topic_turn[1])
        else _short_followup_context(
            subject=subject,
            current_answer=prompt_question,
            history_pairs=history_pairs,
        )
    )
    retrieval_query = filter_question or prompt_question
    if followup_context:
        retrieval_query = followup_context["retrieval_query"]

    practice_push_enabled = not imported and get_settings().chat_practice_push_enabled
    math_practice_requested = (
        practice_push_enabled
        and subject == "数学"
        and subject_guidance_service.is_math_practice_request(payload.message)
    )
    physics_practice_requested = (
        practice_push_enabled
        and subject == "物理"
        and physics_guidance_service.is_practice_request(payload.message)
    )
    active_config = _get_active_agent_config(db)
    incentive_params = incentive_service.resolve_config(active_config.guidance_params if active_config else None)
    params = active_config.guidance_params if active_config else None
    early_stage = socratic_service.infer_stage(len(history_pairs) // 2, params, subject)
    task_question = socratic_service.task_question(
        prompt_question, history_pairs, followup_context is not None, subject=subject,
    ) if not has_image_turn and not practice_review_turn else prompt_question
    if task_question != prompt_question and not followup_context:
        retrieval_query = task_question[:500] + " " + prompt_question
    if not has_image_turn and not practice_review_turn:
        if subject == "数学" and subject_profile_service.is_record_request(prompt_question, subject=subject):
            user_message = _user_message_for_turn(db, conversation.id, user_turn_index)
            event = subject_profile_service.record_error_event(
                db,
                student_id=current_user.id,
                subject=subject,
                conversation_id=conversation.id,
                message_id=user_message.id if user_message else None,
                evidence_text=_physics_error_record_evidence(prompt_question, history_pairs),
            )
            profile_summary = subject_profile_service.profile_summary(db, student_id=current_user.id, subject=subject)
            response_text = _subject_error_record_response(subject, event.error_type, event.knowledge_point, profile_summary)
            return _complete_early_special_response(
                db,
                conversation=conversation,
                user_turn_index=user_turn_index,
                current_user=current_user,
                payload=payload,
                request=request,
                request_fingerprint=request_fingerprint,
                subject=subject,
                guidance_stage=early_stage,
                selected_model_key=selected_model_key,
                response_text=response_text,
                role_snapshot=role_snapshot,
                incentive_params=incentive_params,
                followup_answered=followup_context is not None,
            )
        if math_practice_requested:
            response_text, response_assets, practice_context_chunks, active_practice = _build_math_practice_response(
                db,
                subject=subject,
                question=retrieval_query,
                student_id=current_user.id,
                student_grade=current_user.grade,
                issued_turn_index=user_turn_index,
            )
            return _complete_early_special_response(
                db,
                conversation=conversation,
                user_turn_index=user_turn_index,
                current_user=current_user,
                payload=payload,
                request=request,
                request_fingerprint=request_fingerprint,
                subject=subject,
                guidance_stage=early_stage,
                selected_model_key=selected_model_key,
                response_text=response_text,
                assets=response_assets,
                context_chunks=practice_context_chunks,
                active_practice=active_practice,
                role_snapshot=role_snapshot,
                incentive_params=incentive_params,
                followup_answered=followup_context is not None,
            )
        if subject == "英语" and subject_profile_service.is_vocabulary_request(prompt_question):
            result = subject_profile_service.add_english_vocabulary(
                db,
                student_id=current_user.id,
                source_text=prompt_question,
            )
            return _complete_early_special_response(
                db,
                conversation=conversation,
                user_turn_index=user_turn_index,
                current_user=current_user,
                payload=payload,
                request=request,
                request_fingerprint=request_fingerprint,
                subject=subject,
                guidance_stage=early_stage,
                selected_model_key=selected_model_key,
                response_text=_english_vocabulary_response(result),
                role_snapshot=role_snapshot,
                incentive_params=incentive_params,
                followup_answered=followup_context is not None,
            )
        if subject == "语文" and subject_profile_service.is_chinese_material_request(prompt_question):
            result = subject_profile_service.add_chinese_material(
                db,
                student_id=current_user.id,
                source_text=prompt_question,
            )
            return _complete_early_special_response(
                db,
                conversation=conversation,
                user_turn_index=user_turn_index,
                current_user=current_user,
                payload=payload,
                request=request,
                request_fingerprint=request_fingerprint,
                subject=subject,
                guidance_stage=early_stage,
                selected_model_key=selected_model_key,
                response_text=_chinese_material_response(result),
                role_snapshot=role_snapshot,
                incentive_params=incentive_params,
                followup_answered=followup_context is not None,
            )
        if not imported and subject == "物理" and physics_error_profile_service.is_record_request(prompt_question):
            user_message = _user_message_for_turn(db, conversation.id, user_turn_index)
            event = physics_error_profile_service.record_event(
                db,
                student_id=current_user.id,
                subject=subject,
                conversation_id=conversation.id,
                message_id=user_message.id if user_message else None,
                evidence_text=_physics_error_record_evidence(prompt_question, history_pairs),
            )
            profile_summary = physics_error_profile_service.profile_summary(
                db,
                student_id=current_user.id,
                subject=subject,
            )
            response_text = _physics_error_record_response(event.error_type, event.knowledge_point, profile_summary)
            return _complete_early_special_response(
                db,
                conversation=conversation,
                user_turn_index=user_turn_index,
                current_user=current_user,
                payload=payload,
                request=request,
                request_fingerprint=request_fingerprint,
                subject=subject,
                guidance_stage=early_stage,
                selected_model_key=selected_model_key,
                response_text=response_text,
                role_snapshot=role_snapshot,
                incentive_params=incentive_params,
                followup_answered=followup_context is not None,
            )
        if physics_practice_requested:
            response_text, response_assets, practice_context_chunks, active_practice = _build_physics_practice_response(
                db,
                subject=subject,
                question=retrieval_query,
                student_id=current_user.id,
                student_grade=current_user.grade,
                issued_turn_index=user_turn_index,
            )
            return _complete_early_special_response(
                db,
                conversation=conversation,
                user_turn_index=user_turn_index,
                current_user=current_user,
                payload=payload,
                request=request,
                request_fingerprint=request_fingerprint,
                subject=subject,
                guidance_stage=early_stage,
                selected_model_key=selected_model_key,
                response_text=response_text,
                assets=response_assets,
                context_chunks=practice_context_chunks,
                active_practice=active_practice,
                role_snapshot=role_snapshot,
                incentive_params=incentive_params,
                followup_answered=followup_context is not None,
            )

    rag_agent_version = active_config.version if active_config else 0
    rag_topic_seed = _rag_topic_seed(
        retrieval_query,
        history_pairs,
        is_short_followup=followup_context is not None,
    )
    rag_topic_fingerprint = _rag_topic_fingerprint(rag_topic_seed)
    retrieval = None
    if not has_image_turn:
        retrieval = _load_rag_session_cache(
            db,
            conversation_id=conversation.id,
            subject=subject,
            agent_version=rag_agent_version,
            topic_fingerprint=rag_topic_fingerprint,
        )
    if retrieval is None:
        chat_rag_session_cache_total.labels(result="bypass" if has_image_turn else "miss").inc()
        rag_started = perf_counter()
        try:
            student_grade = current_user.grade
            db.commit()  # Release the chat transaction before waiting for a separate retrieval session.
            retrieval = await asyncio.wait_for(
                asyncio.to_thread(_retrieve_context_for_chat, subject, retrieval_query, student_grade=student_grade),
                timeout=CHAT_RAG_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            logger.warning("chat_rag_timeout subject=%s", subject)
            retrieval = RetrievalResult(context="", chunks=[])
        finally:
            chat_rag_retrieval_seconds.observe(perf_counter() - rag_started)
        if not has_image_turn:
            _store_rag_session_cache(
                conversation_id=conversation.id,
                subject=subject,
                agent_version=rag_agent_version,
                topic_fingerprint=rag_topic_fingerprint,
                chunks=retrieval.chunks,
            )
    else:
        chat_rag_session_cache_total.labels(result="hit").inc()
    subject_supplement = ((active_config.subject_prompts or {}).get(subject) or None) if active_config else None
    subject_llm_params = _subject_llm_params(active_config.guidance_params if active_config else None, subject)
    intent_started = perf_counter()
    try:
        subject_mode_override = await _classify_subject_mode(
            guidance_params=params,
            question=task_question,
            subject=subject,
            history_pairs=history_pairs,
            has_image_turn=has_image_turn,
            practice_review_turn=practice_review_turn,
            model_key=selected_model_key,
            strict_model=payload.explicit_model,
        )
    finally:
        chat_intent_classify_seconds.observe(perf_counter() - intent_started)
    historical_images = await _historical_image_context(
        db, conversation, user_turn_index, request, selected_model_key, recover_missing=not has_image_turn, first_turn=first_turn,
    )
    if imported or practice_review_turn or subject != payload.subject or (
        image_understanding is not None and (
            not image_understanding.is_academic or image_understanding.confidence_level == "low"
            or image_understanding.task_status not in {None, "ready"} or image_understanding.uncertainties
        )
    ):
        role_snapshot = role_snapshot.bypassed()
    previous_assistant = next((
        message for message in reversed(conversation.messages)
        if message.role == MessageRole.ASSISTANT and message.delivery_status == "completed"
        and message.turn_index < user_turn_index
    ), None)
    previous_role_id = snapshot_from_persisted_message(previous_assistant).role_id if previous_assistant else None
    role_style_changed = bool(previous_assistant and previous_role_id != role_snapshot.role_id)
    prompt = socratic_service.build_prompt(
        question=prompt_question,
        task_question=task_question,
        subject=subject,
        history=history_pairs,
        retrieved_context=retrieval.context,
        system_prompt=active_config.system_prompt if active_config else socratic_service.base_prompt,
        student_grade=current_user.grade,
        image_summary=image_understanding.prompt_summary if image_understanding else None,
        historical_image_context=historical_images,
        image_confidence=image_understanding.confidence_level if image_understanding else None,
        image_task_ready=bool(image_understanding and image_understanding.task_status == "ready"),
        image_uncertainties=(
            image_understanding.uncertainties if image_understanding and image_understanding.task_status != "ready" else None
        ),
        image_related=has_image_turn or image_understanding is not None,
        guidance_params=active_config.guidance_params if active_config else None,
        practice_context=conversation.active_practice if practice_review_turn else None,
        subject_supplement=subject_supplement,
        subject_mode_override=subject_mode_override,
        role_prompt=role_snapshot.rendered_prompt if role_snapshot.applied else None,
        role_style_changed=role_style_changed and not imported and not practice_review_turn,
    )
    bypassed_role = role_snapshot.bypassed()
    if subject == "数学" and subject_profile_service.is_record_request(prompt_question, subject=subject):
        user_message = _user_message_for_turn(db, conversation.id, user_turn_index)
        event = subject_profile_service.record_error_event(
            db,
            student_id=current_user.id,
            subject=subject,
            conversation_id=conversation.id,
            message_id=user_message.id if user_message else None,
            evidence_text=_physics_error_record_evidence(prompt_question, history_pairs),
        )
        profile_summary = subject_profile_service.profile_summary(db, student_id=current_user.id, subject=subject)
        response_text = _subject_error_record_response(subject, event.error_type, event.knowledge_point, profile_summary)
        response_text, response_assets, grant = _persist_direct_assistant_response(
            db,
            attempt=getattr(request.state, "chat_attempt", None),
            conversation=conversation,
            user_turn_index=user_turn_index,
            subject=subject,
            guidance_stage=prompt.stage,
            selected_model_key=selected_model_key,
            response_text=response_text,
            student_id=current_user.id,
            followup_answered=followup_context is not None,
            incentive_params=incentive_params,
        )
        if payload.request_id:
            request_replay_service.mark_completed(
                user_id=current_user.id,
                request_id=payload.request_id,
                question_hash=request_fingerprint,
                conversation_id=conversation.id,
                turn_index=user_turn_index,
                subject=subject,
                guidance_stage=prompt.stage,
                final_content=response_text,
                assets=response_assets,
                role_snapshot=bypassed_role.replay_snapshot(),
            )
        return StreamingResponse(
            _instant_stream(
                conversation_id=conversation.id,
                guidance_stage=prompt.stage.value,
                content=response_text,
                request=request,
                assets=response_assets,
                role_snapshot=bypassed_role,
                incentive=grant,
            ),
            media_type="text/event-stream",
        )
    if math_practice_requested:
        response_text, response_assets, practice_context_chunks, active_practice = _build_math_practice_response(
            db,
            subject=subject,
            question=retrieval_query,
            student_id=current_user.id,
            student_grade=current_user.grade,
            issued_turn_index=user_turn_index,
        )
        response_text, response_assets, grant = _persist_direct_assistant_response(
            db,
            attempt=getattr(request.state, "chat_attempt", None),
            conversation=conversation,
            user_turn_index=user_turn_index,
            subject=subject,
            guidance_stage=prompt.stage,
            selected_model_key=selected_model_key,
            response_text=response_text,
            assets=response_assets,
            active_practice=active_practice,
            student_id=current_user.id,
            followup_answered=followup_context is not None,
            incentive_params=incentive_params,
        )
        if payload.request_id:
            request_replay_service.mark_completed(
                user_id=current_user.id,
                request_id=payload.request_id,
                question_hash=request_fingerprint,
                conversation_id=conversation.id,
                turn_index=user_turn_index,
                subject=subject,
                guidance_stage=prompt.stage,
                final_content=response_text,
                assets=response_assets,
                role_snapshot=bypassed_role.replay_snapshot(),
            )
        return StreamingResponse(
            _instant_stream(
                conversation_id=conversation.id,
                guidance_stage=prompt.stage.value,
                content=response_text,
                request=request,
                context_chunks=practice_context_chunks,
                assets=response_assets,
                role_snapshot=bypassed_role,
                incentive=grant,
            ),
            media_type="text/event-stream",
        )
    if subject == "英语" and subject_profile_service.is_vocabulary_request(prompt_question):
        result = subject_profile_service.add_english_vocabulary(
            db,
            student_id=current_user.id,
            source_text=prompt_question,
        )
        response_text = _english_vocabulary_response(result)
        response_text, response_assets, grant = _persist_direct_assistant_response(
            db,
            attempt=getattr(request.state, "chat_attempt", None),
            conversation=conversation,
            user_turn_index=user_turn_index,
            subject=subject,
            guidance_stage=prompt.stage,
            selected_model_key=selected_model_key,
            response_text=response_text,
            student_id=current_user.id,
            followup_answered=followup_context is not None,
            incentive_params=incentive_params,
        )
        if payload.request_id:
            request_replay_service.mark_completed(
                user_id=current_user.id,
                request_id=payload.request_id,
                question_hash=request_fingerprint,
                conversation_id=conversation.id,
                turn_index=user_turn_index,
                subject=subject,
                guidance_stage=prompt.stage,
                final_content=response_text,
                assets=response_assets,
                role_snapshot=bypassed_role.replay_snapshot(),
            )
        return StreamingResponse(
            _instant_stream(
                conversation_id=conversation.id,
                guidance_stage=prompt.stage.value,
                content=response_text,
                request=request,
                assets=response_assets,
                role_snapshot=bypassed_role,
                incentive=grant,
            ),
            media_type="text/event-stream",
        )
    if subject == "语文" and subject_profile_service.is_chinese_material_request(prompt_question):
        result = subject_profile_service.add_chinese_material(
            db,
            student_id=current_user.id,
            source_text=prompt_question,
        )
        response_text = _chinese_material_response(result)
        response_text, response_assets, grant = _persist_direct_assistant_response(
            db,
            attempt=getattr(request.state, "chat_attempt", None),
            conversation=conversation,
            user_turn_index=user_turn_index,
            subject=subject,
            guidance_stage=prompt.stage,
            selected_model_key=selected_model_key,
            response_text=response_text,
            student_id=current_user.id,
            followup_answered=followup_context is not None,
            incentive_params=incentive_params,
        )
        if payload.request_id:
            request_replay_service.mark_completed(
                user_id=current_user.id,
                request_id=payload.request_id,
                question_hash=request_fingerprint,
                conversation_id=conversation.id,
                turn_index=user_turn_index,
                subject=subject,
                guidance_stage=prompt.stage,
                final_content=response_text,
                assets=response_assets,
                role_snapshot=bypassed_role.replay_snapshot(),
            )
        return StreamingResponse(
            _instant_stream(
                conversation_id=conversation.id,
                guidance_stage=prompt.stage.value,
                content=response_text,
                request=request,
                assets=response_assets,
                role_snapshot=bypassed_role,
                incentive=grant,
            ),
            media_type="text/event-stream",
        )
    if not imported and subject == "物理" and physics_error_profile_service.is_record_request(prompt_question):
        user_message = _user_message_for_turn(db, conversation.id, user_turn_index)
        event = physics_error_profile_service.record_event(
            db,
            student_id=current_user.id,
            subject=subject,
            conversation_id=conversation.id,
            message_id=user_message.id if user_message else None,
            evidence_text=_physics_error_record_evidence(prompt_question, history_pairs),
        )
        profile_summary = physics_error_profile_service.profile_summary(db, student_id=current_user.id, subject=subject)
        response_text = _physics_error_record_response(event.error_type, event.knowledge_point, profile_summary)
        response_text, response_assets, grant = _persist_direct_assistant_response(
            db,
            attempt=getattr(request.state, "chat_attempt", None),
            conversation=conversation,
            user_turn_index=user_turn_index,
            subject=subject,
            guidance_stage=prompt.stage,
            selected_model_key=selected_model_key,
            response_text=response_text,
            student_id=current_user.id,
            followup_answered=followup_context is not None,
            incentive_params=incentive_params,
        )
        if payload.request_id:
            request_replay_service.mark_completed(
                user_id=current_user.id,
                request_id=payload.request_id,
                question_hash=request_fingerprint,
                conversation_id=conversation.id,
                turn_index=user_turn_index,
                subject=subject,
                guidance_stage=prompt.stage,
                final_content=response_text,
                role_snapshot=bypassed_role.replay_snapshot(),
            )
        return StreamingResponse(
            _instant_stream(
                conversation_id=conversation.id,
                guidance_stage=prompt.stage.value,
                content=response_text,
                request=request,
                role_snapshot=bypassed_role,
                incentive=grant,
            ),
            media_type="text/event-stream",
        )
    if physics_practice_requested:
        response_text, response_assets, practice_context_chunks, active_practice = _build_physics_practice_response(
            db,
            subject=subject,
            question=retrieval_query,
            student_id=current_user.id,
            student_grade=current_user.grade,
            issued_turn_index=user_turn_index,
        )
        response_text, response_assets, grant = _persist_direct_assistant_response(
            db,
            attempt=getattr(request.state, "chat_attempt", None),
            conversation=conversation,
            user_turn_index=user_turn_index,
            subject=subject,
            guidance_stage=prompt.stage,
            selected_model_key=selected_model_key,
            response_text=response_text,
            assets=response_assets,
            active_practice=active_practice,
            student_id=current_user.id,
            followup_answered=followup_context is not None,
            incentive_params=incentive_params,
        )
        if payload.request_id:
            request_replay_service.mark_completed(
                user_id=current_user.id,
                request_id=payload.request_id,
                question_hash=request_fingerprint,
                conversation_id=conversation.id,
                turn_index=user_turn_index,
                subject=subject,
                guidance_stage=prompt.stage,
                final_content=response_text,
                assets=response_assets,
                role_snapshot=bypassed_role.replay_snapshot(),
            )
        return StreamingResponse(
            _instant_stream(
                conversation_id=conversation.id,
                guidance_stage=prompt.stage.value,
                content=response_text,
                request=request,
                context_chunks=practice_context_chunks,
                assets=response_assets,
                role_snapshot=bypassed_role,
                incentive=grant,
            ),
            media_type="text/event-stream",
        )
    fallback_text = _build_image_grounded_fallback(
        fallback_text=prompt.fallback_text,
        subject=subject,
        understanding=image_understanding if has_image_turn else None,
    )
    safe_rewrite = prompt.fallback_text if history_pairs and not has_image_turn else None

    def rewrite_output(visible: str, *, quality_issue: bool) -> str:
        continuation = prompt.fallback_text if quality_issue else safe_rewrite
        if not continuation:
            continuation = socratic_service.safe_guided_rewrite(
                prompt_question, subject, prompt.stage, image_related=has_image_turn,
            )
        return _compose_safe_rewrite(visible, continuation)

    if imported:
        socratic_service.attach_integration(prompt, imported)
    cache_lookup = QuestionCacheLookup(cache_key=None, answer=None)
    # Legacy cached answers may have been produced by another model on the fallback route.
    if not imported and role_snapshot.kind != "teacher_sim" and not role_style_changed and not payload.explicit_model and not payload.deep_reasoning and not practice_review_turn and question_cache_service.is_cacheable(
        history_pairs=history_pairs,
        question=retrieval_query,
        has_image_turn=has_image_turn,
    ):
        cache_lookup = question_cache_service.lookup(
            subject=subject,
            question=retrieval_query,
            guidance_stage=prompt.stage,
            agent_version=active_config.version if active_config else 0,
            chunks=retrieval.chunks,
            llm_model=selected_model_key,
            teaching_mode=subject_mode_override.value if subject_mode_override else None,
            role_revision_hash=role_snapshot.cache_digest(),
            student_grade=current_user.grade,
        )
        if cache_lookup.answer and not reply_quality_issue(cache_lookup.answer) and (
            not role_snapshot.applied or not unsafe_role_output(cache_lookup.answer)
        ):
            response_text = cache_lookup.answer
            suggested_replies: list[str] = []
            grant: dict[str, Any] | None = None
            conversation.subject = subject
            conversation.guidance_stage = prompt.stage
            db.add(conversation)
            existing_assistant = _assistant_message_for_turn(db, conversation.id, user_turn_index)
            if existing_assistant:
                response_text = existing_assistant.content
                suggested_replies = list(existing_assistant.suggested_replies or [])
                role_snapshot = snapshot_from_persisted_message(existing_assistant)
            else:
                suggested_replies = await _generate_suggested_replies(
                    subject=subject,
                    guidance_stage=prompt.stage,
                    current_question=prompt_question,
                    assistant_response=response_text,
                    history_pairs=history_pairs,
                    model_key=selected_model_key,
                )
                assistant_message = Message(
                    conversation_id=conversation.id,
                    role=MessageRole.ASSISTANT,
                    content=response_text,
                    suggested_replies=suggested_replies,
                    turn_index=user_turn_index,
                    guidance_stage=prompt.stage,
                    llm_model_key=selected_model_key,
                    agent_role_revision_id=role_snapshot.revision_id if role_snapshot.applied else None,
                    agent_role_snapshot=role_snapshot.public_snapshot() if role_snapshot.applied else None,
                )
                db.add(assistant_message)
                db.flush()
                if chat_attempt is not None:
                    chat_attempt.assistant_message_id = assistant_message.id
                grant = _record_turn_incentives(
                    db,
                    student_id=current_user.id,
                    conversation_id=conversation.id,
                    turn_index=user_turn_index,
                    subject=subject,
                    followup_answered=followup_context is not None,
                    practice_review_turn=False,
                    response_text=response_text,
                    incentive_params=incentive_params,
                )
                guidance_stage_total.labels(stage=prompt.stage.value).inc()
            db.commit()
            if payload.request_id:
                request_replay_service.mark_completed(
                    user_id=current_user.id,
                    request_id=payload.request_id,
                    question_hash=request_fingerprint,
                    conversation_id=conversation.id,
                    turn_index=user_turn_index,
                    subject=subject,
                    guidance_stage=prompt.stage,
                    final_content=response_text,
                    suggested_replies=suggested_replies,
                    role_snapshot=role_snapshot.replay_snapshot(),
                )
            return StreamingResponse(
                _instant_stream(
                    conversation_id=conversation.id,
                    guidance_stage=prompt.stage.value,
                    content=response_text,
                    request=request,
                    context_chunks=len(retrieval.chunks),
                    suggested_replies=suggested_replies,
                    role_snapshot=role_snapshot,
                    incentive=grant,
                ),
                media_type="text/event-stream",
            )

    profile_scope = (
        profile_started is not None and not role_snapshot.applied
        and not practice_review_turn and decision.subject == subject
    )
    if profile_scope and payload.retry_of and not has_image_turn:
        with question_profile_collector.isolated_chat_hook(), Session(bind=db.get_bind()) as profile_db:
            profile_origin = question_profile_collector.retry_origin(
                profile_db, request_id=payload.retry_of, student_id=current_user.id,
                subject=subject, classroom_id=current_user.classroom_id, started_at=profile_started,
                conversation_id=conversation.id, user_message_id=getattr(request.state, "chat_user_message_id", None),
            )

    quota_reservation: QuotaReservation | None = None
    if payload.deep_reasoning and not role_snapshot.applied:
        prompt.messages[0]["content"] += (
            "\n本轮使用深度分析，但不公开内部推理原文。"
            "请在正文前用 <learning_summary>...</learning_summary> 输出面向学生的公开学习思路摘要，"
            "只写1至3句，说明先核对哪些条件、如何选择模型，不写最终答案、标准解或计算结果。"
            "摘要与正文均须保留题干给出的物体、装置和条件，不得用相似资料或常见模型的对象替换它们。"
            "资料与题干冲突时以题干为准；必要条件缺失时向学生询问，不得自行补全。"
            "如需输出模式标签，模式标签仍放在最前面，然后才是摘要。摘要之后继续正常的苏格拉底引导。"
        )
    elif role_snapshot.applied:
        prompt.messages[0]["content"] += "\n只输出给学生看的正文，不输出学习思路摘要或摘要标签。"
    quota_usage: LLMUsage | None = None
    if selected_model_config is not None:
        quota_result = llm_quota_service.check_and_reserve(
            db=db,
            user=current_user,
            model_config=selected_model_config,
            request_id=payload.request_id,
            prompt_messages=prompt.messages,
        )
        if isinstance(quota_result, QuotaDenied):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE
                if quota_result.code == "llm_quota_unavailable"
                else status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": quota_result.code,
                    "message": quota_result.message,
                    "model_key": quota_result.model_key,
                    "billing_mode": quota_result.billing_mode,
                    "reset_hint": quota_result.reset_hint,
                },
            )
        quota_reservation = quota_result

    queue_wait_started = perf_counter()
    try:
        llm_queue_depth.set(queue_service.waiting)
        ticket_context = queue_service.reserve()
        ticket = await ticket_context.__aenter__()
    except QueueFullError as exc:
        if quota_reservation is not None:
            llm_quota_service.release(quota_reservation)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="当前排队人数较多，请稍后重试") from exc
    finally:
        chat_queue_wait_seconds.observe(perf_counter() - queue_wait_started)
        llm_queue_depth.set(queue_service.waiting)

    async def event_stream():
        nonlocal quota_usage
        emitted_text = ""
        emitted_visible = False
        mode_parser = LeadingModeTagParser() if prompt.fact_mode_offered else None
        role_turn = role_snapshot.applied
        terminal_role = role_snapshot
        summary_parser = LearningSummaryParser() if payload.deep_reasoning and not role_turn else None
        learning_summary = ""
        quality_filter = QualitySignalFilter() if incentive_params.get("llm_signal_enabled") else None
        resolved_mode: str | None = None
        pending_buffer = ""
        llm_stream = None
        pending_provider_event = None
        disconnected = False
        first_token_observed = False
        should_send_done = True
        math_followup = subject == "数学" and bool(history_pairs) and not practice_review_turn and not has_image_turn
        hold_for_validation = bool(imported or role_turn)
        role_truncated = False
        hint_id = None
        stop_streaming = False
        profile_safety_rewrite = False
        reply_quality_rewrite = False
        provider_stream_started = False
        actual_model_key = None
        actual_provider_model = None
        usage_recorded = False
        ticket_released = False
        suggested_replies: list[str] = []
        turn_persisted = False
        next_topic_check_at = 180
        assistant_message_id: int | None = None
        practice_review_persisted = False
        incentive_grant: dict[str, Any] | None = None
        counts_sse_connection = not isinstance(request, _BackgroundRequest)
        if counts_sse_connection:
            sse_active_connections.inc()

        async def release_ticket_once() -> None:
            nonlocal ticket_released
            if ticket_released:
                return
            with suppress(Exception):
                await ticket_context.__aexit__(None, None, None)
            ticket_released = True
            llm_queue_depth.set(queue_service.waiting)

        def settle_usage(*, charge_quota: bool = True) -> None:
            nonlocal usage_recorded
            if quota_reservation is not None and provider_stream_started and not usage_recorded:
                usage_recorded = True
                token_billed = quota_reservation.billing_mode == QuotaBillingMode.TOKEN_USAGE
                if quota_usage is not None:
                    source = "provider_usage"
                    estimated = False
                    usages = {
                        "prompt_tokens": quota_usage.prompt_tokens,
                        "completion_tokens": quota_usage.completion_tokens,
                        "total_tokens": quota_usage.total_tokens,
                        "reasoning_tokens": quota_usage.reasoning_tokens,
                        "prompt_cache_hit_tokens": quota_usage.prompt_cache_hit_tokens,
                        "prompt_cache_miss_tokens": quota_usage.prompt_cache_miss_tokens,
                    }
                else:
                    source = "local_estimate" if token_billed else "request_count"
                    estimated = token_billed
                    usages = {"total_tokens": quota_reservation.reserved_amount if token_billed else 0}
                try:
                    llm_quota_service.reconcile(
                        db=db,
                        reservation=quota_reservation,
                        source=source,
                        estimated=estimated,
                        user_id=current_user.id,
                        conversation_id=conversation.id,
                        message_id=assistant_message_id,
                        request_id=payload.request_id,
                        actual_model_key=actual_model_key,
                        actual_provider_model=actual_provider_model,
                        charge_quota=charge_quota,
                        **usages,
                    )
                except QuotaSettlementError as exc:
                    request.state.topic_audit["_quota_settlement"] = {
                        "billing_mode": quota_reservation.billing_mode.value,
                        "reserved_amount": quota_reservation.reserved_amount,
                        "source": source,
                        "reason": str(exc),
                        **usages,
                    }
                    raise
            elif quota_reservation is not None and not usage_recorded:
                usage_recorded = True
                llm_quota_service.release(quota_reservation)

        try:
            yield _sse_event(
                "meta",
                {
                    "conversation_id": conversation.id,
                    "user_message_id": getattr(request.state, "chat_user_message_id", None),
                    "guidance_stage": prompt.stage.value,
                    "queue_waiting_before": ticket.waiting_before,
                    "context_chunks": len(retrieval.chunks),
                    "request_id": getattr(request.state, "request_id", None),
                    "deep_reasoning": payload.deep_reasoning,
                    **role_snapshot.meta_payload(),
                },
            )
            quota_max_tokens = (
                selected_model_config.quota_policy.max_completion_tokens
                if selected_model_config and selected_model_config.quota_policy
                else None
            )
            subject_max_tokens = subject_llm_params.get("max_tokens")
            candidate_max_tokens = [value for value in (quota_max_tokens, subject_max_tokens) if value]
            if math_followup:
                evidence = await math_step_evidence(
                    payload.message, history_pairs, historical_images, selected_model_key, strict_model=payload.explicit_model,
                )
                if evidence:
                    prompt.messages[0]["content"] += "\n" + evidence
            llm_stream = _stream_llm_events(
                prompt.messages,
                fallback_text,
                model_key=selected_model_key,
                max_completion_tokens=min(candidate_max_tokens) if candidate_max_tokens else None,
                temperature=subject_llm_params.get("temperature"),
                top_p=subject_llm_params.get("top_p"),
                deep_reasoning=payload.deep_reasoning,
                strict_model=payload.explicit_model,
                **({"report_incomplete": True} if role_turn else {}),
            )
            reasoning_started = perf_counter()
            if payload.deep_reasoning:
                yield _sse_event("reasoning_progress", {"summary": "模型正在分析题目，复杂问题可能需要更长时间。", "elapsed_seconds": 0})

            while True:
                if await request.is_disconnected():
                    disconnected = True
                    should_send_done = False
                    chat_stream_disconnect_total.inc()
                    break

                try:
                    if pending_provider_event is None:
                        pending_provider_event = asyncio.create_task(anext(llm_stream))
                    completed, _ = await asyncio.wait(
                        {pending_provider_event}, timeout=STREAM_HEARTBEAT_SECONDS
                    )
                    if not completed:
                        # A heartbeat must not cancel the provider's pending read.
                        yield _sse_event("heartbeat", {"conversation_id": conversation.id})
                        if payload.deep_reasoning:
                            yield _sse_event("reasoning_progress", {"summary": "正在等待模型完成分析，连接正常，可以随时停止。", "elapsed_seconds": int(perf_counter() - reasoning_started)})
                        continue
                    provider_event = pending_provider_event.result()
                    pending_provider_event = None
                except StopAsyncIteration:
                    break

                if provider_event.type == "reasoning_progress":
                    if imported:
                        continue
                    yield _sse_event("reasoning_progress", {"summary": provider_event.content, "elapsed_seconds": int(perf_counter() - reasoning_started)})
                    continue
                if provider_event.type == "usage":
                    quota_usage = provider_event.usage
                    continue
                if provider_event.type == "incomplete" and role_turn:
                    role_truncated = True
                    if not provider_stream_started:
                        provider_stream_started = True
                        actual_model_key = provider_event.model_key
                        actual_provider_model = provider_event.provider_model or None
                    continue

                provider_chunk = provider_event.content
                if provider_chunk and not provider_stream_started:
                    provider_stream_started = True
                    actual_model_key = provider_event.model_key
                    actual_provider_model = provider_event.provider_model or None
                    if not payload.explicit_model and (provider_event.used_fallback or (
                        actual_provider_model and selected_model_config is not None
                        and (actual_provider_model != selected_model_config.provider_model
                             or provider_event.provider_name != selected_model_config.provider_account.provider_name)
                    )):
                        yield _sse_event("model_route", {"fallback": True})
                if mode_parser is not None and resolved_mode is None:
                    parsed_mode, provider_chunk = mode_parser.feed(provider_chunk)
                    if parsed_mode is not None:
                        resolved_mode = parsed_mode
                if quality_filter is not None:
                    provider_chunk = quality_filter.feed(provider_chunk)
                if summary_parser is not None:
                    summary, provider_chunk = summary_parser.feed(provider_chunk)
                    if (
                        not imported and summary
                        and not re.search(r"(?:答案|结果|选项)(?:就)?[是为:：]", re.sub(r"\s+", "", summary))
                        and not reply_quality_issue(summary)
                        and filter_service.validate_answer(summary, subject=subject).allowed
                        and filter_service.validate_answer(re.sub(r"\s+", "", summary), subject=subject).allowed
                    ):
                        learning_summary = summary
                        yield _sse_event("learning_summary", {"content": summary})
                if role_turn and (role_truncated or len(pending_buffer) + len(provider_chunk) > _ROLE_ANSWER_BUFFER_LIMIT):
                    role_truncated = True
                    pending_buffer = ""
                    continue
                pending_buffer += provider_chunk
                segments: list[str] = []
                if hold_for_validation:
                    continue
                early_validation = filter_service.validate_answer(
                    pending_buffer,
                    skip_direct_answer=practice_review_turn,
                    subject=subject,
                    question=prompt_question,
                )
                if math_followup and early_validation.issues == ["direct_answer_detected"]:
                    # A token ending in a number or unit can still be part of a condition.
                    # Judge the completed sentence before replacing the tutor's response.
                    hold_for_validation = True
                    continue
                immediate_safety_failure = not early_validation.allowed or bool(reply_quality_issue(pending_buffer))
                if emitted_visible or len(pending_buffer) >= 180 or immediate_safety_failure:
                    ready, held = (
                        (pending_buffer, "") if immediate_safety_failure else split_pending_reply_tail(pending_buffer)
                    )
                    segments, pending_buffer = _split_stream_buffer(ready, force=immediate_safety_failure)
                    pending_buffer += held
                for segment_index, segment in enumerate(segments):
                    initial_topic_check = not emitted_visible
                    if initial_topic_check:
                        segment = segment.lstrip()
                        if not segment:
                            continue
                        emitted_visible = True
                    candidate_text = f"{emitted_text}{segment}"
                    check_topic = initial_topic_check or len(candidate_text) >= next_topic_check_at
                    validation_text = (
                        candidate_text + "".join(segments[segment_index + 1:]) + pending_buffer
                        if initial_topic_check else candidate_text
                    )
                    validation = await _validate_stream_answer(
                        validation_text,
                        skip_direct_answer=practice_review_turn,
                        subject=subject,
                        question=prompt_question,
                        model_key=selected_model_key,
                        check_topic=check_topic,
                        strict_model=payload.explicit_model,
                    )
                    if check_topic:
                        next_topic_check_at = max(len(candidate_text), 180) + 240
                    if math_followup and validation.issues == ["direct_answer_detected"]:
                        hold_for_validation = True
                        pending_buffer = "".join(segments[segment_index:]) + pending_buffer
                        break
                    if not validation.allowed:
                        profile_safety_rewrite = True
                        reply_quality_rewrite = bool(REPLY_QUALITY_ISSUES.intersection(validation.issues))
                        _record_stream_safety_rewrite(validation, subject=subject)
                        record_topic_output(request.state.topic_audit, issues=validation.issues, rule_id=validation.rule_id)
                        rewritten_text = rewrite_output(emitted_text, quality_issue=reply_quality_rewrite)
                        delta = rewritten_text[len(emitted_text) :]
                        emitted_text = rewritten_text
                        pending_buffer = ""
                        if delta:
                            if not first_token_observed:
                                chat_first_token_seconds.observe(perf_counter() - started)
                                first_token_observed = True
                            yield _sse_event("chunk", {"content": delta})
                        stop_streaming = True
                        break

                    emitted_text = candidate_text
                    if not first_token_observed:
                        chat_first_token_seconds.observe(perf_counter() - started)
                        first_token_observed = True
                    yield _sse_event("chunk", {"content": segment})

                if stop_streaming:
                    break

            # Release the provider response before sending done or starting the
            # suggested-reply request, including after a safety rewrite.
            if not disconnected:
                await llm_stream.aclose()
                llm_stream = None

            if mode_parser is not None and resolved_mode is None:
                pending_buffer += mode_parser.flush()
                resolved_mode = mode_parser.resolved_mode
            if quality_filter is not None and not disconnected:
                pending_buffer += quality_filter.flush()
            if summary_parser is not None and not disconnected:
                pending_buffer += summary_parser.flush()

            if role_turn and not disconnected:
                candidate = _strip_role_summaries(pending_buffer)
                pending_buffer = ""
                validation = OutputValidation(False, ["role_incomplete_output"])
                if candidate and not role_truncated:
                    validation = await _validate_stream_answer(
                        candidate, skip_direct_answer=False, subject=subject, question=prompt_question,
                        model_key=selected_model_key, check_topic=True, strict_model=payload.explicit_model,
                        role_output=True,
                    )
                if not validation.allowed:
                    profile_safety_rewrite = True
                    terminal_role = role_snapshot.rewritten()
                    request.state.topic_audit["role_rewritten"] = True
                    _record_stream_safety_rewrite(validation, subject=subject)
                    record_topic_output(request.state.topic_audit, issues=validation.issues, rule_id=validation.rule_id)
                    candidate = rewrite_output("", quality_issue=False).strip()
                    for safe_candidate in (candidate, "你能先指出题目要求判断的那个物理量吗？"):
                        checked = await _validate_stream_answer(
                            safe_candidate, skip_direct_answer=False, subject=subject, question=prompt_question,
                            model_key=selected_model_key, role_output=True,
                        )
                        if safe_candidate and checked.allowed:
                            candidate = safe_candidate
                            break
                    else:
                        raise LLMCallError(MODEL_CALL_FAILED_MESSAGE)
                if await request.is_disconnected():
                    disconnected = True
                    should_send_done = False
                    chat_stream_disconnect_total.inc()
                else:
                    chat_first_token_seconds.observe(perf_counter() - started)
                    first_token_observed = True
                    for offset in range(0, len(candidate), 32):
                        segment = candidate[offset:offset + 32]
                        emitted_text += segment
                        yield _sse_event("chunk", {"content": segment})

            if imported and not disconnected and pending_buffer:
                try:
                    await link.checked_context(db, current_user.id, conversation.id, generation=imported["nav_id"], asking=True)
                    if issue := reply_quality_issue(pending_buffer):
                        profile_safety_rewrite = True
                        _record_stream_safety_rewrite(OutputValidation(False, [issue]), subject=subject)
                        record_topic_output(request.state.topic_audit, issues=[issue], rule_id=None)
                        pending_buffer = ""
                    checked = socratic_service.integration_response(pending_buffer, imported, prompt.stage, prompt_question, history_pairs)
                    hint_id = integration_receipts.allocate(db, imported)
                except IntegrationFault:
                    should_send_done = False
                    yield _sse_event("error", {"message": "原资源已变化或暂时无法访问，请刷新后重试。"})
                    return
                pending_buffer = ""
                for offset in range(0, len(checked), 32):
                    segment = checked[offset:offset+32]
                    emitted_text += segment
                    yield _sse_event("chunk", {"content": segment, **({"hint_id": hint_id} if hint_id and not offset else {})})

            if not disconnected and pending_buffer:
                if math_followup:
                    segments, pending_buffer = [pending_buffer], ""
                else:
                    segments, pending_buffer = _split_stream_buffer(pending_buffer, force=True)
                for segment_index, segment in enumerate(segments):
                    initial_topic_check = not emitted_visible
                    if initial_topic_check:
                        segment = segment.lstrip()
                        if not segment:
                            continue
                        emitted_visible = True
                    candidate_text = f"{emitted_text}{segment}"
                    check_topic = hold_for_validation or initial_topic_check or len(candidate_text) >= next_topic_check_at
                    validation_text = (
                        candidate_text + "".join(segments[segment_index + 1:]) + pending_buffer
                        if initial_topic_check else candidate_text
                    )
                    validation = await _validate_stream_answer(
                        validation_text,
                        skip_direct_answer=practice_review_turn,
                        subject=subject,
                        question=prompt_question,
                        model_key=selected_model_key,
                        check_topic=check_topic,
                        math_context=prompt.messages if math_followup else None,
                        strict_model=payload.explicit_model,
                    )
                    if check_topic:
                        next_topic_check_at = max(len(candidate_text), 180) + 240
                    if not validation.allowed:
                        profile_safety_rewrite = True
                        reply_quality_rewrite = bool(REPLY_QUALITY_ISSUES.intersection(validation.issues))
                        _record_stream_safety_rewrite(validation, subject=subject)
                        record_topic_output(request.state.topic_audit, issues=validation.issues, rule_id=validation.rule_id)
                        if math_followup and validation.issues == ["direct_answer_detected"]:
                            rewritten_text = await _repair_math_followup(
                                prompt.messages, visible=emitted_text, question=prompt_question,
                                model_key=selected_model_key, token_limit=min(candidate_max_tokens or [400]),
                                strict_model=payload.explicit_model,
                            )
                        else:
                            rewritten_text = rewrite_output(emitted_text, quality_issue=reply_quality_rewrite)
                        delta = rewritten_text[len(emitted_text) :]
                        emitted_text = rewritten_text
                        if delta:
                            if not first_token_observed:
                                chat_first_token_seconds.observe(perf_counter() - started)
                                first_token_observed = True
                            yield _sse_event("chunk", {"content": delta})
                        break
                    emitted_text = candidate_text
                    if not first_token_observed:
                        chat_first_token_seconds.observe(perf_counter() - started)
                        first_token_observed = True
                    yield _sse_event("chunk", {"content": segment})

            if should_send_done and not emitted_text.strip():
                raise LLMCallError(MODEL_CALL_FAILED_MESSAGE)
            if should_send_done:
                emitted_text = emitted_text.strip()
                await release_ticket_once()
                assistant_message = _assistant_message_for_turn(db, conversation.id, user_turn_index)
                new_assistant = assistant_message is None
                if assistant_message is None:
                    assistant_message = Message(
                        conversation_id=conversation.id,
                        role=MessageRole.ASSISTANT,
                        content=emitted_text,
                        suggested_replies=suggested_replies,
                        turn_index=user_turn_index,
                        guidance_stage=prompt.stage,
                        llm_model_key=selected_model_key,
                        agent_role_revision_id=terminal_role.revision_id,
                        agent_role_snapshot=terminal_role.public_snapshot(),
                    )
                    db.add(assistant_message)
                    db.flush()
                else:
                    emitted_text = assistant_message.content
                    suggested_replies = list(assistant_message.suggested_replies or [])
                    terminal_role = snapshot_from_persisted_message(assistant_message)
                assistant_message_id = assistant_message.id
                if hint_id:
                    integration_sql(db, "UPDATE integration_hint SET message_id=:m WHERE hint_id=:h", m=assistant_message_id, h=hint_id)
                user_message_id = getattr(request.state, "chat_user_message_id", None)
                if chat_attempt is not None:
                    chat_attempt.assistant_message_id = assistant_message_id
                if (
                    quota_reservation is not None and provider_stream_started
                    and quota_reservation.billing_mode != QuotaBillingMode.FREE_LOCAL
                ):
                    # Old backends exclude blocked assistants from same-turn lookup.
                    # The reason lets the new history API expose this saved answer.
                    assistant_message.delivery_status = BLOCKED_DELIVERY_STATUS
                    assistant_message.failure_reason = QUOTA_SETTLEMENT_CODE
                    _update_user_message_delivery_status(
                        db, user_message_id, UNSETTLED_DELIVERY_STATUS, QUOTA_SETTLEMENT_CODE,
                    )
                    if chat_attempt is not None:
                        chat_attempt.status = UNSETTLED_DELIVERY_STATUS
                    db.commit()
                    turn_persisted = True
                    request.state.chat_settlement_unconfirmed = True

                try:
                    conversation.subject = subject
                    conversation.guidance_stage = prompt.stage
                    if practice_review_turn:
                        conversation.active_practice = None
                    if new_assistant:
                        incentive_grant = _record_turn_incentives(
                            db,
                            student_id=current_user.id,
                            conversation_id=conversation.id,
                            turn_index=user_turn_index,
                            subject=subject,
                            followup_answered=followup_context is not None,
                            practice_review_turn=practice_review_turn,
                            response_text=emitted_text,
                            incentive_params=incentive_params,
                            llm_quality=quality_filter.signal if quality_filter is not None else None,
                        )
                    assistant_message.delivery_status = "completed"
                    assistant_message.failure_reason = None
                    if chat_attempt is not None:
                        chat_attempt.status = "completed"
                    _update_user_message_delivery_status(db, user_message_id, "completed", None)
                    settle_usage()
                    db.commit()
                except Exception:
                    db.rollback()
                    if not turn_persisted:
                        emitted_text = ""
                    raise
                request.state.chat_settlement_unconfirmed = False
                turn_persisted = True
                practice_review_persisted = practice_review_turn
                if new_assistant:
                    guidance_stage_total.labels(stage=prompt.stage.value).inc()
                chat_body_completed_seconds.observe(perf_counter() - started)
                if (
                    profile_scope and new_assistant and provider_stream_started
                    and not profile_safety_rewrite and not disconnected
                    and (not has_image_turn or (
                        image_understanding is not None and image_understanding.confidence_level == "high"
                        and bool(image_understanding.question_text) and not image_understanding.uncertainties
                    ))
                ):
                    with question_profile_collector.isolated_chat_hook():
                        question_profile_collector.offer(
                            student_id=current_user.id, conversation_id=conversation.id, user_message_id=user_message_id,
                            assistant_message_id=assistant_message_id, subject=subject, classroom_id=current_user.classroom_id,
                            started_at=profile_started, image_anchor=has_image_turn, origin=profile_origin,
                        )
                yield _sse_event("done", {
                    "content": emitted_text, "assets": [], "suggested_replies": [],
                    **({"learning_summary": learning_summary} if not role_turn else {}),
                    "agent_role_snapshot": terminal_role.public_snapshot(),
                    "message_id": assistant_message_id,
                    "physics_resources": _physics_resources(subject, payload.message, history_pairs, imported),
                    **({"hint_id": hint_id} if hint_id else {}),
                })
                suggested_replies = [] if imported or terminal_role.role_rewritten else await _generate_suggested_replies(
                    subject=subject, guidance_stage=prompt.stage,
                    current_question=prompt_question, assistant_response=emitted_text,
                    history_pairs=history_pairs, model_key=selected_model_key,
                    strict_model=payload.explicit_model,
                )
                if suggested_replies:
                    persisted_assistant = db.get(Message, assistant_message_id)
                    if persisted_assistant is not None:
                        persisted_assistant.suggested_replies = suggested_replies
                        db.commit()
                if suggested_replies:
                    yield _sse_event("suggested_replies", {"suggested_replies": suggested_replies})
                if incentive_grant and (
                    incentive_grant.get("points_awarded")
                    or incentive_grant.get("new_badges")
                    or incentive_grant.get("level_up")
                ):
                    yield _sse_event("incentive", incentive_grant)
        except QuotaSettlementError:
            should_send_done = False
            request.state.topic_audit["_exit_kind"] = QUOTA_SETTLEMENT_CODE
            yield _sse_event("error", {
                "code": QUOTA_SETTLEMENT_CODE,
                "message": QUOTA_SETTLEMENT_MESSAGE,
                "request_id": payload.request_id,
            })
        except LLMCallError as exc:
            should_send_done = False
            resend_allowed = not provider_stream_started
            message = exc.public_message
            if exc.code == MATH_FOLLOWUP_REPAIR_CODE:
                request.state.topic_audit["_exit_kind"] = exc.code
                try:
                    settle_usage(charge_quota=False)
                except QuotaSettlementError:
                    message = "这一步暂时没能生成合适的引导。草稿已保留，额度状态暂未确认。"
                else:
                    resend_allowed = True
            elif resend_allowed:
                settle_usage()
            if resend_allowed:
                request.state.chat_resend_allowed = True
            request.state.chat_retryable_rejection = (
                exc.code in {"upstream_busy", "selected_model_unavailable"}
                and exc.rejected_before_output and not provider_stream_started
            )
            if (profile_scope and profile_origin and payload.request_id and not has_image_turn
                    and request.state.chat_retryable_rejection):
                with question_profile_collector.isolated_chat_hook(), Session(bind=db.get_bind()) as profile_db:
                    question_profile_collector.remember_retry_origin(
                        profile_db, request_id=payload.request_id, student_id=current_user.id, subject=subject,
                        classroom_id=current_user.classroom_id, started_at=profile_started, conversation_id=conversation.id,
                        user_message_id=getattr(request.state, "chat_user_message_id", None), origin=profile_origin,
                    )
            # Do not persist, reward, cache or replay incomplete/fabricated answers.
            emitted_text = ""
            yield _sse_event("error", {
                "code": exc.code,
                "message": message,
                "resend_allowed": resend_allowed,
                "request_id": payload.request_id,
            })
        except (asyncio.CancelledError, GeneratorExit):
            should_send_done = False
            raise
        finally:
            with CancelScope(shield=True):
                if pending_provider_event is not None:
                    pending_provider_event.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await pending_provider_event
                if llm_stream is not None:
                    with suppress(Exception):
                        await llm_stream.aclose()
                await release_ticket_once()

            try:
                if not turn_persisted:
                    conversation.subject = subject
                    conversation.guidance_stage = prompt.stage
                    practice_review_persisted = should_send_done and practice_review_turn and bool(emitted_text)
                    if practice_review_persisted:
                        conversation.active_practice = None
                    db.add(conversation)
                if emitted_text and not turn_persisted:
                    emitted_text = emitted_text.strip()
                    existing_assistant = _assistant_message_for_turn(db, conversation.id, user_turn_index)
                    if existing_assistant:
                        emitted_text = existing_assistant.content
                        suggested_replies = list(existing_assistant.suggested_replies or [])
                        assistant_message_id = existing_assistant.id
                        terminal_role = snapshot_from_persisted_message(existing_assistant)
                    else:
                        assistant_message = Message(
                            conversation_id=conversation.id,
                            role=MessageRole.ASSISTANT,
                            content=emitted_text,
                            suggested_replies=suggested_replies,
                            turn_index=user_turn_index,
                            guidance_stage=prompt.stage,
                            llm_model_key=selected_model_key,
                            agent_role_revision_id=terminal_role.revision_id,
                            agent_role_snapshot=terminal_role.public_snapshot(),
                        )
                        db.add(assistant_message)
                        db.flush()
                        assistant_message_id = assistant_message.id
                        if should_send_done:
                            incentive_grant = _record_turn_incentives(
                                db,
                                student_id=current_user.id,
                                conversation_id=conversation.id,
                                turn_index=user_turn_index,
                                subject=subject,
                                followup_answered=followup_context is not None,
                                practice_review_turn=practice_review_turn,
                                response_text=emitted_text,
                                incentive_params=incentive_params,
                                llm_quality=quality_filter.signal if quality_filter is not None else None,
                            )
                        guidance_stage_total.labels(stage=prompt.stage.value).inc()
                if not turn_persisted:
                    db.commit()
                if practice_review_persisted:
                    chat_practice_review_total.labels(subject=subject).inc()
                if should_send_done and resolved_mode == "fact":
                    chat_fact_mode_total.labels(subject=subject).inc()
                    logger.info(
                        "chat_fact_mode",
                        extra={
                            "student_id": current_user.id,
                            "conversation_id": conversation.id,
                            "subject": subject,
                        },
                    )
                settlement_unconfirmed = getattr(request.state, "chat_settlement_unconfirmed", False)
                if not settlement_unconfirmed:
                    settle_usage()
                if emitted_text and (should_send_done or turn_persisted or disconnected) and not settlement_unconfirmed:
                    if should_send_done and cache_lookup.cache_key and not has_image_turn and not reply_quality_rewrite and (
                        not role_turn or (
                            turn_persisted and new_assistant and terminal_role.applied
                            and not profile_safety_rewrite and not role_truncated
                        )
                    ):
                        question_cache_service.store_answer(cache_lookup.cache_key, emitted_text)
                    if payload.request_id:
                        request_replay_service.mark_completed(
                            user_id=current_user.id,
                            request_id=payload.request_id,
                            question_hash=request_fingerprint,
                            conversation_id=conversation.id,
                            turn_index=user_turn_index,
                            subject=subject,
                            guidance_stage=prompt.stage,
                            final_content=emitted_text,
                            suggested_replies=suggested_replies,
                            role_snapshot=terminal_role.replay_snapshot(),
                        )
            except Exception:
                db.rollback()
                raise
            finally:
                if should_send_done:
                    chat_full_response_seconds.observe(perf_counter() - started)
                if counts_sse_connection:
                    sse_active_connections.dec()

    return StreamingResponse(event_stream(), media_type="text/event-stream")


def _update_user_message_delivery_status(
    db: Session, message_id: int | None, delivery_status: str, failure_reason: str | None,
) -> None:
    if message_id is None:
        return
    user_message = db.get(Message, message_id)
    # A done frame must never resurrect a blocked turn.
    if (
        user_message is None
        or user_message.role != MessageRole.USER
        or user_message.delivery_status in {"completed", BLOCKED_DELIVERY_STATUS}
    ):
        return
    user_message.delivery_status = delivery_status
    user_message.failure_reason = None if delivery_status == "completed" else (failure_reason or delivery_status)[:500]


def _set_user_message_delivery_status(
    db: DbSession,
    *,
    message_id: int | None,
    delivery_status: str,
    failure_reason: str | None = None,
) -> None:
    if message_id is None:
        return
    try:
        _update_user_message_delivery_status(db, message_id, delivery_status, failure_reason)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(
            "Failed to update message delivery status: message_id=%s status=%s",
            message_id,
            delivery_status,
        )


def _cleanup_empty_new_conversation(db: DbSession, payload: ChatRequest, request: Request) -> None:
    if payload.conversation_id is not None:
        return
    conversation_id = getattr(request.state, "chat_conversation_id", None)
    if conversation_id is None:
        return
    try:
        message_count = db.scalar(select(func.count(Message.id)).where(Message.conversation_id == conversation_id)) or 0
        conversation = db.get(Conversation, conversation_id)
        if message_count == 0 and conversation is not None:
            db.delete(conversation)
            db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to clean empty conversation_id=%s", conversation_id)


def _exception_reason(exc: BaseException) -> str:
    detail = getattr(exc, "detail", None)
    if detail is not None:
        return json.dumps(detail, ensure_ascii=False) if isinstance(detail, (dict, list)) else str(detail)
    return str(exc) or type(exc).__name__


def _discard_pending_attachment(request: Request) -> None:
    storage_key = getattr(request.state, "chat_pending_attachment_key", None)
    if storage_key:
        chat_attachment_service.delete(storage_key)
        request.state.chat_pending_attachment_key = None


_user_generation_locks: dict[int, asyncio.Lock] = {}


async def _acquire_generation_lock(user_id: int) -> asyncio.Lock:
    lock = _user_generation_locks.setdefault(user_id, asyncio.Lock())
    if lock.locked():
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="已有一个回答正在生成，请等待完成或停止后重试")
    await lock.acquire()
    return lock


async def stream_chat(
    payload: ChatRequest,
    db: DbSession,
    current_user: CurrentUser,
    request: Request,
    *,
    image_upload: UploadFile | None = None,
):
    """Serialize generation and keep the persisted user turn aligned with SSE."""
    if not is_valid_subject(payload.subject):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unsupported subject")
    ensure_chat_allowed(current_user)
    generation_lock = await _acquire_generation_lock(current_user.id)
    attempt = start_topic_audit(user_id=current_user.id, request_id=payload.request_id)
    request.state.topic_audit = attempt
    try:
        response = await _stream_chat(payload, db, current_user, request, image_upload=image_upload)
    except BaseException as exc:
        finish_topic_audit(attempt, "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed")
        _set_user_message_delivery_status(
            db,
            message_id=getattr(request.state, "chat_user_message_id", None),
            delivery_status="cancelled" if isinstance(exc, asyncio.CancelledError) else "failed",
            failure_reason=_exception_reason(exc),
        )
        _cleanup_empty_new_conversation(db, payload, request)
        generation_lock.release()
        raise
    finally:
        _discard_pending_attachment(request)

    audit_conversation_id = getattr(request.state, "chat_conversation_id", None)
    bind_topic_message(
        attempt, conversation_id=audit_conversation_id,
        message_id=getattr(request.state, "chat_user_message_id", None),
        conversation_created_at=getattr(request.state, "chat_conversation_created_at", None),
        turn_index=getattr(request.state, "chat_user_turn_index", None),
    )
    original_iterator = response.body_iterator

    async def consume():
        delivery_status: str | None = None
        failure_reason: str | None = None
        try:
            async for frame in original_iterator:
                frame_text = frame.decode("utf-8") if isinstance(frame, bytes) else frame
                observe_topic_frame(attempt, frame_text)
                if frame_text.startswith("event: done\n") and delivery_status is None:
                    persisted_attempt = getattr(request.state, "chat_attempt", None)
                    if persisted_attempt is None or persisted_attempt.status != "completed":
                        _update_user_message_delivery_status(
                            db, getattr(request.state, "chat_user_message_id", None), "completed", None,
                        )
                        if persisted_attempt is not None:
                            persisted_attempt.status = "completed"
                        db.commit()
                    delivery_status = "completed"
                elif frame_text.startswith("event: error\n") and delivery_status is None:
                    delivery_status = (
                        UNSETTLED_DELIVERY_STATUS if getattr(request.state, "chat_settlement_unconfirmed", False)
                        else "failed"
                    )
                    try:
                        failure_reason = json.loads(frame_text.split("data: ", 1)[1].splitlines()[0]).get("message")
                    except (ValueError, IndexError, AttributeError):
                        failure_reason = "generation_failed"
                yield frame
            if delivery_status:
                request.state.chat_terminal_status = (
                    "retryable" if delivery_status == "failed"
                    and getattr(request.state, "chat_retryable_rejection", False) else delivery_status
                )
        except asyncio.CancelledError:
            if delivery_status is None:
                delivery_status = "cancelled"
                failure_reason = "本次生成已停止"
            raise
        except GeneratorExit:
            if delivery_status is None:
                delivery_status = "cancelled"
                failure_reason = "连接已关闭"
            raise
        except BaseException as exc:
            if delivery_status is None:
                delivery_status = "failed"
                failure_reason = _exception_reason(exc)
            raise
        finally:
            if getattr(request.state, "chat_settlement_unconfirmed", False):
                delivery_status = UNSETTLED_DELIVERY_STATUS
                attempt["_exit_kind"] = QUOTA_SETTLEMENT_CODE
            finish_topic_audit(attempt, delivery_status or "cancelled")
            if delivery_status not in {"completed", UNSETTLED_DELIVERY_STATUS}:
                _set_user_message_delivery_status(
                    db,
                    message_id=getattr(request.state, "chat_user_message_id", None),
                    delivery_status=delivery_status or "cancelled",
                    failure_reason=failure_reason or "连接已关闭",
                )
            try:
                await original_iterator.aclose()
            finally:
                generation_lock.release()

    response.body_iterator = consume()
    return response
