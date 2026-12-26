"""Generate one private explanation decision and publish only confirmed safe replies."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
import json

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
import httpx
from sqlalchemy.exc import SQLAlchemyError

from backend.config import get_settings
from backend.database import SessionLocal
from backend.models.chat_request_attempt import ChatRequestAttempt
from backend.models.conversation import Conversation
from backend.models.llm_model import QuotaBillingMode
from backend.models.teach_back import TeachBackState, TeachBackTurn
from backend.models.integration import immediate
from backend.models.user import User
from backend.services import teach_back_policy as policy
from backend.services import teach_back_service as study
from backend.services.background_chat_service import background_chat_service
from backend.services.chat_permission_service import ensure_chat_allowed
from backend.services.llm_service import LLMCallError, LLMUsage, closing_llm_stream, llm_service
from backend.services.queue_service import QueueFullError, queue_service
from backend.services.teach_back_quota_service import (
    TeachBackConflict, TeachBackQuotaUnavailable, TeachBackReservation, TeachBackSettlement,
)


ERRORS = {
    "teach_back_unverified": "这次没能核对，草稿已保留。",
    "teach_back_stopped": "本次讲解已停止。",
    "quota_settlement_unconfirmed": "暂未确认这次讲解的额度，请查看记录，勿重复提交。",
    "chat_replay_unavailable": "原讲解暂无可恢复的结果，请勿重复提交。",
    "topic_classifier_unavailable": "学科识别暂时繁忙，内容已保留，本次不扣答疑次数。",
    "llm_quota_exhausted": "当前模型的讲解额度已用完。",
    "llm_quota_unavailable": "当前无法确认讲解额度，请稍后查看记录。",
    "chat_queue_admission_refused": "当前答疑排队较多，内容已保留。",
    "upstream_busy": "模型暂时繁忙，请查看是否可以重试。",
    "selected_model_unavailable": "当前模型不可用，请检查模型选择。",
}


def frame(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def metadata(turn: TeachBackTurn, state: TeachBackState) -> dict:
    version = turn.result_version if turn.result_version is not None else state.version
    return dict(conversation_id=turn.conversation_id, episode_id=turn.episode_id, request_id=turn.request_id,
                version=version, mode=turn.result_mode or state.mode)


def terminal_frame(turn: TeachBackTurn, state: TeachBackState, status: str) -> str:
    data = metadata(turn, state)
    if status == "completed" and turn.public_reply is not None:
        return frame("done", {**data, "content": turn.public_reply, "assets": [], "suggested_replies": [],
                              "explained": turn.result_action == "close"})
    code = turn.error_code or ("quota_settlement_unconfirmed" if status == "unsettled" else "chat_replay_unavailable")
    return frame("error", {**data, "code": code, "message": ERRORS[code], "retry_allowed": status == "retryable",
                           "resend_allowed": False})


def _persist_result(attempt_id: int, reply: policy.Reply | None, code: str | None, *,
                    intent: TeachBackSettlement | None = None, keep_student: bool = True):
    with SessionLocal() as db, immediate(db):
        attempt = db.get(ChatRequestAttempt, attempt_id)
        turn = db.get(TeachBackTurn, attempt_id)
        state = db.get(TeachBackState, turn.conversation_id)
        conversation = db.get(Conversation, turn.conversation_id)
        anchor = study.current_anchor(db, conversation) if conversation else None
        active = state.pending_attempt_id == attempt_id and anchor is not None and anchor.digest == turn.context_digest
        if not active:
            reply = None
            code = "teach_back_stopped"
            if intent is not None and intent.charge_quota:
                intent = TeachBackSettlement(**{**asdict(intent), "charge_quota": False})
        turn.public_reply = reply.content if reply else None
        turn.result_action = reply.action if reply else None
        turn.result_gap = reply.gap if reply else None
        turn.error_code = code
        if not keep_student or not reply:
            turn.student_text = None
        if intent is not None:
            turn.settlement_json = asdict(intent)
            turn.phase = "settling"
            attempt.status = "unsettled"
        else:
            _finish(attempt, turn, state, active)
    if intent is not None:
        return recover_settlement(attempt_id)


def _finish(attempt, turn, state, active):
    if active:
        state.version += 1
        state.pending_attempt_id = None
        if turn.result_action == "probe":
            state.probe_count += 1
            state.mode = "waiting"
        elif turn.public_reply is not None:
            state.mode = "ordinary"
            state.episode_id = state.anchor_message_id = state.task_start_message_id = state.target = state.context_digest = None
        else:
            state.mode = "waiting" if state.probe_count else "listening"
    turn.result_version = state.version
    turn.result_mode = state.mode
    if turn.public_reply is not None:
        attempt.status = "completed"
    elif turn.settlement_json and turn.settlement_json.get("confirmed_rejection"):
        attempt.status = "retryable" if active else "cancelled"
    else:
        attempt.status = "cancelled" if turn.error_code == "teach_back_stopped" else "failed"
    turn.phase = "finished"


def recover_settlement(attempt_id: int) -> bool:
    with SessionLocal() as db:
        turn = db.get(TeachBackTurn, attempt_id)
        if turn.phase != "settling":
            return turn.phase == "finished"
        lease = TeachBackReservation.restore(turn.reservation_json)
        intent = TeachBackSettlement(**turn.settlement_json)
    try:
        study.quota_service().settle(lease, intent)
        with SessionLocal() as db, immediate(db):
            turn = db.get(TeachBackTurn, attempt_id)
            if turn.phase == "settling":
                attempt = db.get(ChatRequestAttempt, attempt_id)
                state = db.get(TeachBackState, turn.conversation_id)
                conversation = db.get(Conversation, turn.conversation_id)
                anchor = study.current_anchor(db, conversation) if conversation else None
                if state.pending_attempt_id != attempt_id or not anchor or anchor.digest != turn.context_digest:
                    # An earlier committed charge is still settled. A late reply cannot change the active episode.
                    if turn.public_reply is None:
                        turn.error_code = "teach_back_stopped"
                    _finish(attempt, turn, state, False)
                else:
                    _finish(attempt, turn, state, True)
    except (TeachBackConflict, TeachBackQuotaUnavailable, SQLAlchemyError):
        return False
    return True


def release_cancelled(attempt_id: int) -> bool:
    with SessionLocal() as db:
        turn = db.get(TeachBackTurn, attempt_id)
        if turn is None or turn.phase != "cancelling":
            return turn is not None and turn.phase == "finished"
        lease = TeachBackReservation.restore(turn.reservation_json)
    try:
        study.quota_service().release_before_dispatch(lease)
        with SessionLocal() as db, immediate(db):
            turn = db.get(TeachBackTurn, attempt_id)
            if turn.phase == "cancelling":
                state = db.get(TeachBackState, turn.conversation_id)
                _finish(db.get(ChatRequestAttempt, attempt_id), turn, state,
                        state.pending_attempt_id == attempt_id)
                turn.student_text = None
    except (TeachBackConflict, TeachBackQuotaUnavailable, SQLAlchemyError):
        return False
    return True


def _failed_before_provider(attempt_id: int, code: str) -> bool:
    with SessionLocal() as db, immediate(db):
        turn = db.get(TeachBackTurn, attempt_id)
        if turn.phase == "finished":
            return True
        if turn.phase in {"reserving", "reserved", "cancelling"}:
            turn.phase = "cancelling"
            turn.error_code = turn.error_code or code
        elif turn.phase == "accepted":
            turn.error_code = code
            turn.student_text = None
            state = db.get(TeachBackState, turn.conversation_id)
            _finish(db.get(ChatRequestAttempt, attempt_id), turn, state, state.pending_attempt_id == attempt_id)
            return True
        else:
            # There is no trustworthy absence of a provider call after the dispatch claim.
            turn.error_code = "quota_settlement_unconfirmed"
            db.get(ChatRequestAttempt, attempt_id).status = "unsettled"
            turn.student_text = None
            return False
    return release_cancelled(attempt_id)


def _frame_after(attempt_id: int) -> str:
    with SessionLocal() as db:
        turn = db.get(TeachBackTurn, attempt_id)
        state = db.get(TeachBackState, turn.conversation_id)
        attempt = db.get(ChatRequestAttempt, attempt_id)
        if turn.phase == "settling" or (turn.phase == "cancelling" and attempt.status == "running"):
            turn.error_code = "quota_settlement_unconfirmed"
            return terminal_frame(turn, state, "unsettled")
        return terminal_frame(turn, state, attempt.status)


async def _perform(attempt_id: int) -> None:
    with SessionLocal() as db:
        turn = db.get(TeachBackTurn, attempt_id)
        state = db.get(TeachBackState, turn.conversation_id)
        if turn.phase != "accepted" or state.pending_attempt_id != attempt_id:
            return
        conversation = db.get(Conversation, turn.conversation_id)
        anchor = study.current_anchor(db, conversation)
        message = turn.student_text
        target = turn.target
        lease = TeachBackReservation.restore(turn.reservation_json)
        previous = study.completed_turns(db, turn.conversation_id, turn.episode_id)
        history = study.prompt_history(previous)
        gaps = {row.result_gap for row in previous if row.result_gap}
        options = dict(turn.payload_model)
        same_anchor = anchor is not None and anchor.digest == turn.context_digest
    if not same_anchor:
        _failed_before_provider(attempt_id, "teach_back_stopped")
        return
    settings = get_settings()
    classifier = settings.chat_teach_back_classifier_key.strip()
    try:
        async with queue_service.reserve():
            quota = study.quota_service()
            quota.verify_continuity()
            input_label = await policy.classify(message, anchor.context, classifier, before_dispatch=quota.verify_continuity)
            quota.verify_continuity()
            if input_label is None:
                _failed_before_provider(attempt_id, "topic_classifier_unavailable")
                return
            if input_label != "physics":
                reply = {
                    "help": policy.Reply("help", policy.RETURN),
                    "change": policy.Reply("change", policy.RETURN),
                    "boundary": policy.Reply("boundary", policy.BOUNDARY),
                }.get(input_label)
                _persist_result(attempt_id, reply, None if reply else "teach_back_unverified", keep_student=False)
                return
            if target == "diagram" and not anchor.context.image:
                _persist_result(attempt_id, policy.Reply("pause", policy.MISSING_DIAGRAM), None)
                return
            if not quota.reserve(lease):
                with SessionLocal() as db, immediate(db):
                    turn = db.get(TeachBackTurn, attempt_id)
                    turn.phase = "accepted"
                _failed_before_provider(attempt_id, "llm_quota_exhausted")
                return
            with SessionLocal() as db, immediate(db):
                turn = db.get(TeachBackTurn, attempt_id)
                if turn.phase == "reserving":
                    turn.phase = "reserved"
                cancelled = turn.phase == "cancelling"
            if cancelled:
                release_cancelled(attempt_id)
                return
            prompt, fragments = policy.prompt(anchor.context, target, history, message)
            chunks = []
            size = 0
            overflow = False
            incomplete = False
            usage = None
            completion_limit = 1024 if options["deep_reasoning"] else 512
            if lease.billing_mode == QuotaBillingMode.TOKEN_USAGE:
                completion_limit = min(completion_limit, json.loads(lease.policy_json)["max_completion_tokens"])
            try:
                async with closing_llm_stream(quota.stream_events(
                    lease, llm=llm_service, messages=prompt, deep_reasoning=options["deep_reasoning"],
                    max_completion_tokens=completion_limit,
                )) as stream:
                    async for event in stream:
                        if event.type == "usage":
                            usage = event.usage
                        elif event.type == "incomplete":
                            incomplete = True
                        elif event.type == "chunk":
                            size += len(event.content)
                            if size <= 4096:
                                chunks.append(event.content)
                            else:
                                overflow = True
            except LLMCallError as exc:
                # A generic 429 or a connection failure does not certify zero use.
                known_rejection = (
                    exc.code == "upstream_busy" and exc.rejected_before_output and exc.business_code in {1002, 1039}
                    and lease.model.provider_name == "minimax"
                    and lease.model.model_key in study.configured(settings.chat_teach_back_retry_model_keys)
                    and usage is None and not chunks
                )
                if known_rejection:
                    _persist_result(attempt_id, None, "upstream_busy", intent=TeachBackSettlement(False, confirmed_rejection=True))
                else:
                    _failed_before_provider(attempt_id, exc.code if exc.code in ERRORS else "teach_back_unverified")
                return
    except QueueFullError:
        _failed_before_provider(attempt_id, "chat_queue_admission_refused")
        return
    except (TeachBackConflict, TeachBackQuotaUnavailable, HTTPException, httpx.HTTPError):
        _failed_before_provider(attempt_id, "llm_quota_unavailable")
        return

    reply = None
    error_code = "teach_back_unverified"
    try:
        quota.verify_continuity()
        if not overflow and not incomplete:
            candidate = policy.decide(
                "".join(chunks), context=anchor.context, target=target, history=history, fragments=fragments,
                previous_gaps=gaps, limit=settings.chat_teach_back_max_probes,
            )
            label = await policy.classify(
                candidate.content, anchor.context, classifier, before_dispatch=quota.verify_continuity, output=True,
            )
            quota.verify_continuity()
            if label == "physics":
                reply = candidate
    except TeachBackQuotaUnavailable:
        error_code = "llm_quota_unavailable"
    except (ValueError, httpx.HTTPError):
        pass
    lesson = reply is not None and reply.action in {"close", "probe"}
    estimated = usage is None
    if lease.billing_mode == QuotaBillingMode.TOKEN_USAGE and (
        usage is None or not (usage.total_tokens or usage.prompt_tokens + usage.completion_tokens)
    ):
        usage = LLMUsage(total_tokens=lease.reserved_amount)
        estimated = True
    intent = TeachBackSettlement(
        lesson, **asdict(usage or LLMUsage()), estimated=estimated,
    )
    _persist_result(attempt_id, reply, None if reply else error_code, intent=intent,
                    keep_student=reply is not None and reply.action in {"probe", "close", "pause"})


async def produce(attempt_id: int) -> StreamingResponse:
    async def frames():
        with SessionLocal() as db:
            turn = db.get(TeachBackTurn, attempt_id)
            state = db.get(TeachBackState, turn.conversation_id)
            meta = metadata(turn, state)
        yield frame("meta", {**meta, "role_applied": False, "role_status": "bypassed"})
        task = asyncio.create_task(_perform(attempt_id))
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=8)
                if not done:
                    yield frame("heartbeat", {})
            await task
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            _failed_before_provider(attempt_id, "teach_back_stopped")
            raise
        except Exception:
            # Provider text and decision parse errors never reach the job logger.
            _failed_before_provider(attempt_id, "teach_back_unverified")
        yield _frame_after(attempt_id)

    return StreamingResponse(frames(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


async def replay(owner: int, request_id: str, attempt_id: int) -> StreamingResponse:
    try:
        job = background_chat_service.get(owner, request_id)
    except HTTPException:
        job = None
    if job is not None and job.finished_at is None:
        await asyncio.shield(job.ready)
        return subscribe(owner, request_id, job)

    async def frames():
        for check in range(7):
            with SessionLocal() as db:
                turn = study.get_turn(db, owner, request_id)
                user = db.get(User, owner)
                if turn is None or user is None or not user.is_active:
                    return
                try:
                    ensure_chat_allowed(user)
                except HTTPException:
                    return
                attempt = db.get(ChatRequestAttempt, attempt_id)
                working = attempt.status == "running" and turn.phase in {"accepted", "reserving", "reserved", "dispatching"}
            if not working or check == 6:
                await asyncio.to_thread(recover_settlement, attempt_id)
                await asyncio.to_thread(release_cancelled, attempt_id)
                yield _frame_after(attempt_id)
                return
            yield frame("heartbeat", {})
            await asyncio.sleep(0.5)

    return StreamingResponse(frames(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def subscribe(owner: int, request_id: str, job) -> StreamingResponse:
    async def frames():
        async for item in job.subscribe():
            if item.startswith("event: done\n"):
                with SessionLocal() as db:
                    try:
                        user = db.get(User, owner)
                        if user is None or not user.is_active or not study.get_turn(db, owner, request_id):
                            return
                        ensure_chat_allowed(user)
                    except HTTPException:
                        return
            yield item

    return StreamingResponse(frames(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
