"""Private state, authorization and durable admission for teach-back."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, UTC
from hashlib import sha256
import json
import re
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, selectinload

from backend.config import get_settings
from backend.database import SessionLocal
from backend.models.chat_request_attempt import ChatRequestAttempt
from backend.models.conversation import Conversation, Message, MessageRole
from backend.models.integration import immediate
from backend.models.llm_model import LLMModelConfig, QuotaBillingMode
from backend.models.llm_usage import LLMUsageEvent
from backend.models.schemas import TeachBackExit, TeachBackRetryCheck, TeachBackSend, TeachBackStart, TeachBackSummary
from backend.models.system_config import SystemConfig
from backend.models.teach_back import TeachBackState, TeachBackTurn
from backend.models.user import User, UserRole
from backend.services import integration_service
from backend.services.chat_attachment_service import chat_attachment_service
from backend.services.chat_permission_service import ensure_chat_allowed
from backend.services.chat_routing_service import read_chat_assignments
from backend.services.llm_quota_service import valid_provider_request_limits
from backend.services.llm_service import ExactChatModel, chat_model_menu_query, llm_service
from backend.services.socratic_service import socratic_service
from backend.services.store_service import RedisStore, store
from backend.services.subject_availability_service import get_enabled_subjects
from backend.services.teach_back_policy import ListeningContext, prompt
from backend.services.teach_back_quota_service import (
    TeachBackQuotaService, TeachBackQuotaUnavailable, TeachBackReservation, TeachBackSettlement, supports_teach_back_policy,
)
from backend.time_utils import assume_utc
from backend.user_notice import needs_user_notice_acceptance


def error(status: int, code: str, message: str, **fields):
    return HTTPException(status, {"code": code, "message": message, **fields})


def unavailable() -> HTTPException:
    return error(403, "teach_back_disabled", "当前对话暂未开放换我来讲。")


def stale(state: TeachBackState | None) -> HTTPException:
    return error(409, "teach_back_stale", "这段讲解已更新，请查阅后再试。",
                 current_version=state.version if state else 0)


def not_found() -> HTTPException:
    return error(404, "teach_back_not_found", "没有找到这段对话或讲解。")


def generation_busy(request_id: str | None = None) -> HTTPException:
    return error(429, "chat_generation_in_progress", "已有一个回答正在生成。",
                 **({"active_request_id": request_id} if request_id else {}))


def fingerprint(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def configured(value: str) -> set[str]:
    return {entry.strip() for entry in value.split(",") if entry.strip()}


def model_allowlists(settings) -> dict[QuotaBillingMode, set[str]]:
    return {
        QuotaBillingMode.REQUEST_COUNT: configured(settings.chat_teach_back_model_keys),
        QuotaBillingMode.TOKEN_USAGE: configured(settings.chat_teach_back_token_model_keys),
        QuotaBillingMode.FREE_LOCAL: configured(settings.chat_teach_back_free_local_model_keys),
    }


_POLICY_KEY = "chat.teach_back.runtime_policy"


def _policy_version(settings) -> str:
    return fingerprint([
        settings.chat_teach_back_enabled, sorted(configured(settings.chat_teach_back_student_ids)),
        {mode: sorted(keys) for mode, keys in model_allowlists(settings).items()},
        settings.chat_teach_back_classifier_key.strip(), settings.chat_teach_back_redis_run_id.strip(),
    ])


def screens_user(db: Session, user: User) -> bool:
    settings = get_settings()
    return (
        settings.chat_teach_back_enabled and db.get_bind().dialect.name == "sqlite"
        and user.role == UserRole.STUDENT and user.is_active
        and not needs_user_notice_acceptance(user.user_notice_accepted_version)
        and (
            "*" in configured(settings.chat_teach_back_student_ids)
            or str(user.id) in configured(settings.chat_teach_back_student_ids)
        )
        and any(model_allowlists(settings).values())
        and bool(settings.chat_teach_back_classifier_key.strip())
        and isinstance(store, RedisStore) and bool(re.fullmatch(r"[a-f0-9]{40}", settings.chat_teach_back_redis_run_id.strip()))
        and "物理" in get_enabled_subjects(db)
        and _matches_runtime_policy(db, settings)
    )


def _matches_runtime_policy(db: Session, settings) -> bool:
    published = db.get(SystemConfig, _POLICY_KEY, populate_existing=True)
    return published is None or published.value == _policy_version(settings)


def _quota_continuity_verified() -> bool:
    try:
        quota_service().verify_continuity()
    except TeachBackQuotaUnavailable:
        return False
    return True


def permitted_model_configs(db: Session) -> list[LLMModelConfig]:
    settings = get_settings()
    allowlists = model_allowlists(settings)
    keys = set().union(*allowlists.values())
    classifier = settings.chat_teach_back_classifier_key.strip()
    if not keys or not classifier:
        return []
    models = db.scalars(chat_model_menu_query().where(LLMModelConfig.model_key.in_(keys | {classifier}))).all()
    classification = next((model for model in models if model.model_key == classifier), None)
    if (classification is None or not classification.provider_account.is_enabled
            or not valid_provider_request_limits(classification.quota_policy)):
        return []
    assignments = read_chat_assignments(db)
    return [
        item for item in models
        if item.model_key != classifier and assignments.allows_student_model(item.model_key)
        and (item.provider_account_id, item.provider_model) != (classification.provider_account_id, classification.provider_model)
        and item.provider_account.is_enabled and item.quota_policy is not None
        and item.model_key in allowlists[item.quota_policy.billing_mode]
        and supports_teach_back_policy(item)
    ]


def visible_default_model(db: Session) -> str | None:
    assignments = read_chat_assignments(db)
    return next((model.model_key for model in db.scalars(chat_model_menu_query())
                 if assignments.allows_student_model(model.model_key)), None)


def conversation_for(db: Session, owner: int, conversation_id: int) -> Conversation:
    conversation = db.scalar(select(Conversation).where(
        Conversation.id == conversation_id, Conversation.student_id == owner,
        Conversation.deleted_by_student_at.is_(None),
    ))
    if conversation is None:
        raise not_found()
    return conversation


@dataclass(frozen=True)
class Anchor:
    id: int
    task_start_id: int
    task_image_id: int | None
    context: ListeningContext
    digest: str
    targets: list[str]


def _attachment_evidence(message: Message, owner: int) -> tuple[str | None, dict | None]:
    asset = message.attachment
    if asset is None:
        return None, None
    if asset.owner_student_id != owner:
        raise not_found()
    try:
        if asset.ocr_status not in {"paddleocr", "llm_ocr", "multimodal_fallback", "completed"} or not chat_attachment_service.resolve_path(asset.storage_key).is_file():
            return asset.sha256, None
        data = json.loads(asset.understanding_json or "null")
    except (OSError, ValueError, HTTPException):
        return asset.sha256, None
    if not isinstance(data, dict):
        return asset.sha256, None
    context = data.get("_chat_context")
    if isinstance(context, dict) and context.get("task_status") != "ready":
        return asset.sha256, None
    evidence = {key: data[key] for key in ("question_text", "known_conditions", "diagrams") if data.get(key)}
    return asset.sha256, evidence if len(json.dumps(evidence, ensure_ascii=False)) <= 4000 and evidence else None


def current_anchor(db: Session, conversation: Conversation) -> Anchor | None:
    if (
        conversation.subject != "物理" or conversation.is_archived or conversation.resolved
        or conversation.active_practice or conversation.deleted_by_student_at
        or integration_service.context_row(db, conversation.id)
    ):
        return None
    messages = db.scalars(select(Message).options(selectinload(Message.attachment)).where(
        Message.conversation_id == conversation.id,
    ).order_by(Message.id.desc()).limit(40)).all()
    if not messages:
        return None
    latest = messages[0]
    if latest.role != MessageRole.ASSISTANT or latest.delivery_status != "completed" or not latest.content.strip():
        return None
    if latest.agent_role_revision_id or latest.agent_role_snapshot:
        return None
    users = [item for item in reversed(messages) if item.role == MessageRole.USER
             and item.delivery_status == "completed" and item.turn_index <= latest.turn_index]
    if not users or users[-1].turn_index != latest.turn_index:
        return None
    for index in range(len(users) - 1, -1, -1):
        if socratic_service.starts_new_task(users[index].content):
            users = users[index:]
            break
    # A long pre-existing history needs the actual task start, not a guessed rolling-window entry.
    if len(messages) == 40 and users[0].id <= messages[-1].id + 1 and not socratic_service.starts_new_task(users[0].content):
        return None
    original = users[0]
    if any(item.role == MessageRole.ASSISTANT and item.turn_index >= original.turn_index and
           (item.agent_role_revision_id or item.agent_role_snapshot) for item in messages):
        return None
    material = next((item for item in reversed(users) if item.attachment is not None), original)
    attachment_digest, evidence = _attachment_evidence(material, conversation.student_id)
    if not original.content.strip() and not evidence:
        return None
    context = ListeningContext(original.content[:6000], users[-1].content[:2000], latest.content[:4000], evidence)
    digest = fingerprint(["teach_back_v1", latest.id, original.id, users[-1].id, material.id, attachment_digest, asdict(context)])
    return Anchor(latest.id, original.id, material.id if material.attachment else None,
                  context, digest, ["reason", "relation", *(["diagram"] if evidence else [])])


def attempt_for(db: Session, owner: int, request_id: str) -> ChatRequestAttempt | None:
    return db.scalar(select(ChatRequestAttempt).where(
        ChatRequestAttempt.user_id == owner,
        ChatRequestAttempt.request_id_hash == sha256(request_id.encode()).hexdigest(),
    ))


def get_turn(db: Session, owner: int, request_id: str) -> TeachBackTurn | None:
    attempt = attempt_for(db, owner, request_id)
    if attempt is None:
        return None
    turn = db.get(TeachBackTurn, attempt.id)
    if turn is not None:
        conversation_for(db, owner, turn.conversation_id)
    return turn


def summary(db: Session, conversation: Conversation, user: User) -> TeachBackSummary | None:
    if user.role != UserRole.STUDENT:
        return None
    can_use = screens_user(db, user)
    state = db.get(TeachBackState, conversation.id)
    if not can_use and state is None:
        return None
    try:
        ensure_chat_allowed(user)
        anchor = current_anchor(db, conversation) if can_use else None
    except HTTPException:
        anchor = None
    keys = [row.model_key for row in permitted_model_configs(db)] if anchor and _quota_continuity_verified() else []
    turns = db.execute(select(TeachBackTurn, ChatRequestAttempt.status)
                      .join(ChatRequestAttempt, ChatRequestAttempt.id == TeachBackTurn.attempt_id).where(
        TeachBackTurn.conversation_id == conversation.id, TeachBackTurn.anchor_message_id.is_not(None),
        or_(ChatRequestAttempt.status == "unsettled", and_(
            ChatRequestAttempt.status == "completed", TeachBackTurn.public_reply.is_not(None),
            TeachBackTurn.student_text.is_not(None),
        )),
    ).order_by(TeachBackTurn.attempt_id.desc()).limit(30)).all()
    pending = db.get(TeachBackTurn, state.pending_attempt_id) if state and state.pending_attempt_id else None
    if state is not None and pending is None:
        pending = _unfinished(db, conversation.id)
    pending_status = db.get(ChatRequestAttempt, pending.attempt_id).status if pending else None
    return TeachBackSummary(
        conversation_id=conversation.id, available=bool(anchor and keys),
        version=state.version if state else 0, mode=state.mode if state else "ordinary",
        allowed_targets=anchor.targets if anchor else [], allowed_model_keys=keys,
        latest_anchor_message_id=anchor.id if anchor else None,
        episode_id=state.episode_id if state else None, anchor_message_id=state.anchor_message_id if state else None,
        task_start_message_id=anchor.task_start_id if anchor else (state.task_start_message_id if state else None),
        task_image_message_id=anchor.task_image_id if anchor else None, target=state.target if state else None,
        pending=pending is not None, pending_request_id=pending.request_id if pending else None,
        pending_status=pending_status,
        turns=[dict(request_id=row.request_id, episode_id=row.episode_id, anchor_message_id=row.anchor_message_id,
                    target=row.target, status=status, message=row.student_text if status == "completed" else "",
                    content=row.public_reply if status == "completed" else "",
                    explained=status == "completed" and row.result_action == "close")
               for row, status in reversed(turns)],
    )


def _unfinished(db: Session, cid: int) -> TeachBackTurn | None:
    return db.scalar(select(TeachBackTurn).join(ChatRequestAttempt, ChatRequestAttempt.id == TeachBackTurn.attempt_id)
                     .where(TeachBackTurn.conversation_id == cid, ChatRequestAttempt.status.in_(("running", "unsettled")),
                            TeachBackTurn.phase.in_(("dispatching", "settling", "cancelling", "reserving", "reserved")))
                     .order_by(TeachBackTurn.attempt_id.desc()).limit(1))


def _recent_generation(db: Session, owner: int) -> bool:
    cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().chat_request_replay_ttl_seconds)
    return db.scalar(select(ChatRequestAttempt.id).where(
        ChatRequestAttempt.user_id == owner, ChatRequestAttempt.status == "running",
        ChatRequestAttempt.updated_at >= cutoff,
    ).limit(1)) is not None


def leave(db: Session, state: TeachBackState, *, ordinary: bool) -> TeachBackTurn | None:
    turn = db.get(TeachBackTurn, state.pending_attempt_id) if state.pending_attempt_id else None
    state.version += 1
    state.mode = "ordinary" if ordinary else ("waiting" if state.probe_count else "listening")
    state.pending_attempt_id = None
    if ordinary:
        state.episode_id = state.anchor_message_id = state.task_start_message_id = state.target = state.context_digest = None
    if turn and turn.phase in {"accepted", "reserved", "reserving"}:
        turn.student_text = None
        if turn.phase in {"reserved", "reserving"}:
            turn.phase = "cancelling"
        else:
            db.get(ChatRequestAttempt, turn.attempt_id).status = "cancelled"
            turn.phase = "finished"
        turn.error_code = "teach_back_stopped"
    return turn


def invalidate(db: Session, cid: int) -> None:
    state = db.get(TeachBackState, cid)
    if state is not None and state.mode != "ordinary":
        leave(db, state, ordinary=True)


def revoke_active_episodes(db: Session, *, owner_id: int | None = None) -> None:
    """Revoke within the transaction publishing the new authorization policy."""
    if db.get_bind().dialect.name != "sqlite":
        return
    states = select(TeachBackState).where(TeachBackState.mode != "ordinary")
    if owner_id is not None:
        states = states.join(Conversation).where(Conversation.student_id == owner_id)
    for state in db.scalars(states):
        turn = leave(db, state, ordinary=True)
        if turn is not None and turn.phase == "dispatching":
            # A different process may still report actual use. Detach the
            # response while preserving its original accounting identity.
            turn.student_text = None
            turn.error_code = "quota_settlement_unconfirmed"
            db.get(ChatRequestAttempt, turn.attempt_id).status = "unsettled"


def publish_runtime_policy(db: Session) -> None:
    """Apply deployment flags before accepting requests, including on an empty rollout."""
    if db.get_bind().dialect.name != "sqlite":
        return
    settings = get_settings()
    value = _policy_version(settings)
    with immediate(db):
        published = db.get(SystemConfig, _POLICY_KEY)
        if not settings.chat_teach_back_enabled or published is None or published.value != value:
            revoke_active_episodes(db)
        if published is None:
            db.add(SystemConfig(key=_POLICY_KEY, value=value))
        else:
            published.value = value


def guard_ordinary(db: Session, cid: int | None, *, lock: bool = False) -> None:
    if not cid or db.get_bind().dialect.name != "sqlite":
        return
    settings = get_settings()
    if not settings.chat_teach_back_enabled and _matches_runtime_policy(db, settings):
        return
    with db.no_autoflush:
        if lock and db.get_bind().dialect.name == "sqlite":
            db.execute(update(TeachBackState).where(TeachBackState.conversation_id == cid).values(version=TeachBackState.version))
        state = db.get(TeachBackState, cid, populate_existing=True)
    if state is not None and state.mode != "ordinary":
        raise error(409, "teach_back_active", "这道题正在讲解，请先回到普通答疑。")
    if state is not None:
        live = db.scalar(select(TeachBackTurn).join(ChatRequestAttempt, ChatRequestAttempt.id == TeachBackTurn.attempt_id)
                         .where(TeachBackTurn.conversation_id == cid, TeachBackTurn.phase == "dispatching",
                                ChatRequestAttempt.status == "running").limit(1))
        if live is not None:
            raise generation_busy(live.request_id)


def control(db: Session, user: User, cid: int, payload: TeachBackStart | TeachBackExit):
    if db.get_bind().dialect.name != "sqlite":
        raise unavailable()
    with immediate(db):
        conversation = conversation_for(db, user.id, cid)
        state = db.get(TeachBackState, cid)
        if isinstance(payload, TeachBackExit):
            if state is None or state.mode == "ordinary":
                return summary(db, conversation, user), None
            if state.version != payload.expected_version or state.episode_id != payload.episode_id:
                raise stale(state)
            cancelled = leave(db, state, ordinary=True)
            return summary(db, conversation, user), cancelled.attempt_id if cancelled else None
        ensure_chat_allowed(user)
        if not screens_user(db, user) or not permitted_model_configs(db):
            raise unavailable()
        if not _quota_continuity_verified():
            raise error(503, "llm_quota_unavailable", "讲解计量服务当前不可用。")
        anchor = current_anchor(db, conversation)
        if not anchor:
            raise unavailable()
        if anchor.id != payload.anchor_message_id or (state and state.mode != "ordinary") or (
            payload.expected_version != (state.version if state else 0)
        ):
            raise stale(state)
        if payload.target not in anchor.targets:
            raise error(422, "teach_back_invalid_target", "这个目标需要可读的原题图。")
        if pending := _unfinished(db, cid):
            raise generation_busy(pending.request_id)
        if _recent_generation(db, user.id):
            raise generation_busy()
        if state is None:
            state = TeachBackState(conversation_id=cid, version=0)
            db.add(state)
        state.version += 1
        state.mode = "listening"
        state.episode_id = uuid4().hex
        state.anchor_message_id = anchor.id
        state.task_start_message_id = anchor.task_start_id
        state.target = payload.target
        state.context_digest = anchor.digest
        state.probe_count = 0
        db.flush()
        return summary(db, conversation, user), None


def quota_service() -> TeachBackQuotaService:
    return TeachBackQuotaService(
        store, SQLiteTeachBackJournal(), redis_run_id=get_settings().chat_teach_back_redis_run_id.strip(),
        session_factory=SessionLocal,
    )


@dataclass(frozen=True)
class Admission:
    attempt_id: int
    is_new: bool


def _model_snapshot(payload: TeachBackSend):
    return dict(llm_model=payload.llm_model, explicit_model=payload.explicit_model, deep_reasoning=payload.deep_reasoning)


def send_fingerprint(cid: int, payload: TeachBackSend, message: str) -> str:
    return fingerprint(["teach_back_v1", cid, payload.model_dump(exclude={"message"}), message])


def _assert_active(db: Session, user: User, cid: int, episode: str, version: int):
    conversation = conversation_for(db, user.id, cid)
    ensure_chat_allowed(user)
    if not screens_user(db, user):
        raise unavailable()
    state = db.get(TeachBackState, cid)
    anchor = current_anchor(db, conversation)
    if (
        state is None or state.version != version or state.episode_id != episode
        or state.mode not in {"listening", "waiting"} or anchor is None or state.context_digest != anchor.digest
    ):
        raise stale(state)
    if not _quota_continuity_verified():
        raise error(503, "llm_quota_unavailable", "讲解计量服务当前不可用。")
    return state, anchor


def _retry_parent(db: Session, user: User, request_id: str, state: TeachBackState, message: str, options: dict):
    parent = attempt_for(db, user.id, request_id)
    turn = get_turn(db, user.id, request_id)
    expired = parent and assume_utc(parent.updated_at) + timedelta(
        seconds=get_settings().chat_request_replay_ttl_seconds,
    ) <= datetime.now(UTC)
    original = TeachBackSend(
        episode_id=turn.episode_id, expected_version=turn.input_version,
        request_id=turn.request_id, message=message, **turn.payload_model,
    ) if turn and message else None
    if (
        not parent or not turn or parent.status != "retryable" or parent.previous_attempt_id is not None or expired
        or turn.conversation_id != state.conversation_id or turn.episode_id != state.episode_id
        or turn.context_digest != state.context_digest or turn.result_version != state.version
        or original is None or parent.fingerprint != send_fingerprint(turn.conversation_id, original, message) or any(
            value is not None and value != turn.payload_model.get(key) for key, value in options.items()
        )
        or db.scalar(select(ChatRequestAttempt.id).where(ChatRequestAttempt.previous_attempt_id == parent.id))
        or db.scalar(select(LLMUsageEvent.id).where(
            LLMUsageEvent.user_id == user.id, LLMUsageEvent.request_id == request_id,
        ).limit(1))
    ):
        raise error(409, "teach_back_retry_unavailable", "这次讲解已不能重试，请查看原记录。")
    return parent, turn


def retry_check(db: Session, user: User, request_id: str, draft: TeachBackRetryCheck):
    if not get_turn(db, user.id, request_id):
        raise not_found()
    state, _ = _assert_active(db, user, draft.conversation_id, draft.episode_id, draft.expected_version)
    _, turn = _retry_parent(db, user, request_id, state, draft.message.strip(),
                            draft.model_dump(include={"llm_model", "explicit_model", "deep_reasoning"}))
    return {"retry_allowed": True, "current_version": state.version, "version": state.version,
            "request_id": request_id, "episode_id": turn.episode_id}


def completed_turns(db: Session, cid: int, episode_id: str) -> list[TeachBackTurn]:
    return list(db.scalars(select(TeachBackTurn).join(ChatRequestAttempt).where(
        TeachBackTurn.conversation_id == cid, TeachBackTurn.episode_id == episode_id,
        ChatRequestAttempt.status == "completed",
    ).order_by(TeachBackTurn.attempt_id)))


def prompt_history(turns: list[TeachBackTurn]) -> list[tuple[str, str]]:
    return [(row.student_text, row.public_reply) for row in turns if row.student_text and row.public_reply][-2:]


def admit(db: Session, user: User, cid: int, payload: TeachBackSend) -> Admission:
    if db.get_bind().dialect.name != "sqlite":
        raise unavailable()
    message = payload.message.strip()
    if not message or payload.retry_of == payload.request_id:
        raise error(422, "teach_back_invalid", "请填写要讲解的内容。")
    request_fingerprint = send_fingerprint(cid, payload, message)
    with immediate(db):
        conversation_for(db, user.id, cid)
        attempt = attempt_for(db, user.id, payload.request_id)
        if attempt:
            turn = db.get(TeachBackTurn, attempt.id)
            if turn is None or turn.conversation_id != cid or attempt.fingerprint != request_fingerprint:
                raise error(409, "request_conflict", "这个请求已用于不同的内容。")
            return Admission(attempt.id, False)
        state, anchor = _assert_active(db, user, cid, payload.episode_id, payload.expected_version)
        if pending := _unfinished(db, cid):
            raise generation_busy(pending.request_id)
        if _recent_generation(db, user.id):
            raise generation_busy()
        options = _model_snapshot(payload)
        models = permitted_model_configs(db)
        model = next((item for item in models if item.model_key == payload.llm_model), None)
        if model is None or (not payload.explicit_model and visible_default_model(db) != model.model_key) or (
            payload.deep_reasoning and not llm_service._interactive_text_options(
                llm_service._provider_for_config(model), deep_reasoning=True,
            )
        ):
            raise error(422, "selected_model_unavailable", "当前模型不可用，请检查模型选择。")
        parent, parent_turn = _retry_parent(db, user, payload.retry_of, state, message, options) if payload.retry_of else (None, None)
        prompt_messages = None
        if model.quota_policy.billing_mode == QuotaBillingMode.TOKEN_USAGE:
            history = prompt_history(completed_turns(db, cid, payload.episode_id))
            prompt_messages, _ = prompt(anchor.context, state.target, history, message)
        try:
            lease = quota_service().prepare(
                user=user, conversation_id=cid, request_id=payload.request_id, fingerprint=request_fingerprint, model_config=model,
                prompt_messages=prompt_messages,
            )
        except (RuntimeError, ValueError):
            raise error(503, "llm_quota_unavailable", "讲解计量服务当前不可用。") from None
        if parent_turn:
            original_lease = TeachBackReservation.restore(parent_turn.reservation_json)
            if original_lease.model != lease.model or original_lease.policy_json != lease.policy_json:
                raise error(409, "teach_back_retry_unavailable", "原请求的模型或额度策略已变化，请查阅原记录。")
        attempt = ChatRequestAttempt(
            user_id=user.id, request_id_hash=sha256(payload.request_id.encode()).hexdigest(),
            fingerprint=request_fingerprint, status="running", previous_attempt_id=parent.id if parent else None,
        )
        db.add(attempt)
        db.flush()
        db.add(TeachBackTurn(
            attempt_id=attempt.id, conversation_id=cid, episode_id=state.episode_id,
            anchor_message_id=anchor.id, target=state.target, context_digest=anchor.digest,
            request_id=payload.request_id, student_text=message, input_version=payload.expected_version,
            payload_model=options, reservation_json=asdict(lease),
        ))
        state.pending_attempt_id = attempt.id
        state.mode = "checking"
        state.version += 1
        return Admission(attempt.id, True)


class SQLiteTeachBackJournal:
    @staticmethod
    def _find(db: Session, lease: TeachBackReservation):
        request = attempt_for(db, lease.user_id, lease.request_id)
        turn = db.get(TeachBackTurn, request.id) if request else None
        if turn is None or not turn.reservation_json or TeachBackReservation.restore(turn.reservation_json) != lease:
            return None
        return turn if request.fingerprint == lease.fingerprint else None

    def begin_reservation(self, lease: TeachBackReservation) -> bool:
        with SessionLocal() as db, immediate(db):
            turn = self._find(db, lease)
            state = db.get(TeachBackState, lease.conversation_id)
            if turn is None or state is None or turn.phase != "accepted" or state.pending_attempt_id != turn.attempt_id:
                return False
            turn.phase = "reserving"
            return True

    def begin_dispatch(self, lease: TeachBackReservation) -> bool:
        with SessionLocal() as db, immediate(db):
            turn = self._find(db, lease)
            state = db.get(TeachBackState, lease.conversation_id)
            user = db.get(User, lease.user_id)
            if turn is None or state is None or user is None or turn.phase != "reserved" or state.pending_attempt_id != turn.attempt_id or not screens_user(db, user):
                return False
            ensure_chat_allowed(user)
            anchor = current_anchor(db, conversation_for(db, lease.user_id, lease.conversation_id))
            selectable = permitted_model_configs(db)
            if not anchor or anchor.digest != turn.context_digest or not any(
                ExactChatModel.from_config(model) == lease.model for model in selectable
            ):
                return False
            if not turn.payload_model["explicit_model"] and visible_default_model(db) != lease.model.model_key:
                return False
            turn.phase = "dispatching"
            return True

    def confirm_cancellation(self, lease: TeachBackReservation) -> bool:
        with SessionLocal() as db:
            turn = self._find(db, lease)
            return turn is not None and turn.phase == "cancelling"

    def read_settlement(self, lease: TeachBackReservation) -> TeachBackSettlement | None:
        with SessionLocal() as db:
            turn = self._find(db, lease)
            if turn is not None and turn.phase in {"settling", "finished"} and turn.settlement_json:
                return TeachBackSettlement(**turn.settlement_json)
            return None
