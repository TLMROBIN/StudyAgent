import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO

from fastapi import HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
import httpx
import pytest
from sqlalchemy import select
from starlette.datastructures import Headers

from backend.models.conversation import ChatMessageAttachment, Conversation, Message, MessageRole
from backend.models.chat_request_attempt import ChatRequestAttempt
from backend.models.llm_model import LLMModelConfig
from backend.models.llm_usage import LLMUsageEvent
from backend.models.schemas import ChatRequest, ChatRetryCheck
from backend.routers import chat
from backend.services.background_chat_service import BackgroundChatService
from backend.services.chat_image_understanding_service import ImageUnderstandingResult
from backend.services.llm_service import LLMCallError
from backend.services.metrics_service import sse_active_connections
from backend.services.rag_service import RetrievalResult
from backend.services.store_service import MemoryStore
from tests.test_chat_stream import (
    _build_session_factory, _create_request_count_model, _create_student, _make_test_image_bytes,
    _parse_sse, _read_streaming_response,
)


def test_subscriber_disconnect_during_thinking_does_not_cancel_generation():
    async def scenario():
        service = BackgroundChatService()
        finish = asyncio.Event()
        calls = []

        async def produce():
            calls.append(True)
            async def frames():
                yield 'meta'
                await finish.wait()
                yield 'answer'
            return StreamingResponse(frames())

        job = service.start(1, 'request', 'same', produce)
        viewer = job.subscribe()
        assert await anext(viewer) == 'meta'
        await viewer.aclose()
        assert not job.task.done()
        # Retrying the same POST attaches to the same producer.
        assert service.start(1, 'request', 'same', produce) is job
        with pytest.raises(HTTPException) as mismatch:
            service.start(1, 'request', 'different', produce)
        assert mismatch.value.status_code == 409
        with pytest.raises(HTTPException) as stranger:
            service.get(2, 'request')
        assert stranger.value.status_code == 404
        finish.set()
        await job.task
        assert [frame async for frame in job.subscribe()] == ['meta', 'answer']
        assert len(calls) == 1
    asyncio.run(scenario())


def test_explicit_stop_and_shutdown_release_producer():
    async def scenario():
        service = BackgroundChatService()
        closed = asyncio.Event()
        async def produce():
            async def frames():
                try:
                    yield 'meta'
                    await asyncio.Event().wait()
                finally:
                    closed.set()
            return StreamingResponse(frames())
        job = service.start(1, 'request', 'same', produce)
        await asyncio.shield(job.ready)
        await service.shutdown()
        assert closed.is_set()
        assert job.finished_at is not None
    asyncio.run(scenario())


def test_shutdown_drains_a_detached_job_when_requested():
    async def scenario():
        service = BackgroundChatService()
        finish = asyncio.Event()

        async def produce():
            async def frames():
                yield "meta"
                await finish.wait()
                yield "done"

            return StreamingResponse(frames())

        job = service.start(1, "request", "same", produce)
        viewer = job.subscribe()
        assert await anext(viewer) == "meta"
        await viewer.aclose()
        drain = asyncio.create_task(service.shutdown(drain=True))
        await asyncio.sleep(0)
        assert not drain.done()
        finish.set()
        await asyncio.wait_for(drain, 1)
        assert job.frames == ["meta", "done"]

    asyncio.run(scenario())


def test_stop_before_post_prevents_late_generation():
    async def scenario():
        service = BackgroundChatService()
        async def produce():
            pytest.fail('stopped request must not start')
        assert await service.stop(1, 'late-post') is None
        with pytest.raises(HTTPException) as stopped:
            service.start(1, 'late-post', 'fingerprint', produce)
        assert stopped.value.status_code == 409
    asyncio.run(scenario())


def test_generation_conflict_exposes_only_the_current_users_job():
    async def scenario():
        service = BackgroundChatService()

        async def produce():
            await asyncio.Event().wait()

        service.start(1, "first-tab", "first", produce)
        stranger_job = service.start(2, "another-account", "second", produce)
        try:
            with pytest.raises(HTTPException) as conflict:
                service.start(1, "second-tab", "different", produce)
            assert conflict.value.status_code == 429
            assert conflict.value.detail["code"] == "chat_generation_in_progress"
            assert conflict.value.detail["active_request_id"] == "first-tab"
            assert await service.stop(2, "first-tab") is None
            assert await service.stop(1, "first-tab") is not None
            assert not stranger_job.task.done()
            service.start(1, "second-tab", "different", produce)
        finally:
            await service.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("request_type, increment", [(Request, 1), (chat._BackgroundRequest, 0)])
def test_instant_stream_counts_only_http_subscribers(request_type, increment):
    async def scenario():
        before = sse_active_connections._value.get()
        stream = chat._instant_stream(
            conversation_id=None,
            guidance_stage="initial_guidance",
            content="请先找出题目中的已知条件。",
            request=request_type({"type": "http", "state": {}, "headers": []}),
        )
        try:
            assert "event: meta" in await anext(stream)
            assert sse_active_connections._value.get() == before + increment
        finally:
            await stream.aclose()
        assert sse_active_connections._value.get() == before
    asyncio.run(scenario())


def test_disconnect_while_preparing_keeps_producer_and_ready_future_alive():
    async def scenario():
        service = BackgroundChatService()
        finish = asyncio.Event()
        async def produce():
            await finish.wait()
            async def frames():
                yield 'answer'
            return StreamingResponse(frames())
        job = service.start(1, 'preparing', 'same', produce)
        viewer = asyncio.create_task(anext(job.subscribe()))
        await asyncio.sleep(0)
        viewer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await viewer
        assert not job.ready.cancelled()
        assert not job.task.done()
        finish.set()
        await job.task
        assert [frame async for frame in job.subscribe()] == ['answer']
    asyncio.run(scenario())


def test_background_endpoint_persists_full_answer_after_request_session_closes(monkeypatch):
    factory = _build_session_factory()
    student = _create_student(factory)
    _create_request_count_model(factory, model_key="deepseek-v4-flash", limit=1)
    monkeypatch.setattr(chat.llm_service, "_session_factory", factory)
    monkeypatch.setattr(chat.llm_quota_service, "store", MemoryStore())
    service = BackgroundChatService()
    monkeypatch.setattr(chat, 'background_chat_service', service)
    monkeypatch.setattr(chat.rag_service, 'retrieve', lambda *a, **k: RetrievalResult(context='', chunks=[]))
    monkeypatch.setattr(chat.question_cache_service, 'store_backend', MemoryStore())
    monkeypatch.setattr(chat.request_replay_service, 'store_backend', MemoryStore())
    monkeypatch.setattr(chat.question_cache_service, 'is_cacheable', lambda **k: False)
    calls = []

    async def scenario():
        finish = asyncio.Event()
        async def provider(messages, fallback_text):
            calls.append(True)
            await finish.wait()
            yield '先圈出题目中的已知条件。'
            yield '你准备选择哪个物理模型？'
        async def suggestions(**kwargs):
            return []
        async def academic_topic(**kwargs):
            return 'academic'
        monkeypatch.setattr(chat.intent_classify_service, 'classify_topic', academic_topic)
        monkeypatch.setattr(chat.llm_service, 'stream_response', provider)
        monkeypatch.setattr(chat.suggested_reply_service, 'generate', suggestions)
        payload = ChatRequest(
            subject='物理', message='圆周运动如何判断受力', request_id='background-test', llm_model='deepseek-v4-flash',
        )
        async def parse(request):
            return payload, None
        monkeypatch.setattr(chat, '_parse_stream_request_payload', parse)
        request = Request({'type': 'http', 'state': {}, 'headers': []})
        session = factory()
        response = await chat.stream_chat_endpoint(request, session, student)
        assert 'event: meta' in await anext(response.body_iterator)
        with factory() as duplicate_session:
            duplicate = await chat.stream_chat_endpoint(request, duplicate_session, student)
        await response.body_iterator.aclose()
        session.close()
        job = service.get(student.id, payload.request_id)
        assert not job.task.done()
        finish.set()
        await job.task
        assert 'event: done' in await _read_streaming_response(duplicate)
        with factory() as check:
            rows = check.scalars(select(Message).order_by(Message.id)).all()
            assert [row.role for row in rows] == [MessageRole.USER, MessageRole.ASSISTANT]
            assert rows[1].content == '先圈出题目中的已知条件。你准备选择哪个物理模型？'
            usage = check.scalars(select(LLMUsageEvent)).one()
            assert (usage.request_id, usage.message_id, usage.request_count) == (payload.request_id, rows[1].id, 1)
            response = await chat.resume_chat_request(payload.request_id, request, check, student)
            events = _parse_sse(await _read_streaming_response(response))
            assert next(data['content'] for event, data in events if event == 'done') == rows[1].content
            # Completed reply can also be restored after in-memory stream retention ends.
            service.jobs.clear()
            response = await chat.resume_chat_request(payload.request_id, request, check, student)
            assert 'event: done' in await _read_streaming_response(response)
            # The POST fallback also returns the cached answer after the one-use quota is exhausted.
            response = await chat.stream_chat_endpoint(request, check, student)
            assert 'event: done' in await _read_streaming_response(response)
            service.jobs.clear()
            chat.request_replay_service.store_backend.delete(f"chat_request:{student.id}:{payload.request_id}")
            response = await chat.resume_chat_request(payload.request_id, request, check, student)
            assert next(data["content"] for event, data in _parse_sse(await _read_streaming_response(response)) if event == "done") == rows[1].content
            response = await chat.stream_chat_endpoint(request, check, student)
            assert "event: done" in await _read_streaming_response(response)
            receipt = check.scalar(select(ChatRequestAttempt))
            assert (receipt.status, receipt.user_message_id, receipt.assistant_message_id) == (
                "completed", rows[0].id, rows[1].id,
            )
        assert len(calls) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize("partial", [False, True])
def test_rebuilt_job_does_not_repeat_failed_attempt_or_settlement(monkeypatch, partial):
    factory = _build_session_factory()
    student = _create_student(factory)
    other_student = _create_student(factory)
    _create_request_count_model(factory, model_key="deepseek-v4-flash", limit=2)
    service = BackgroundChatService()
    monkeypatch.setattr(chat, "background_chat_service", service)
    monkeypatch.setattr(chat.llm_service, "_session_factory", factory)
    monkeypatch.setattr(chat.llm_quota_service, "store", MemoryStore())
    monkeypatch.setattr(chat.request_replay_service, "store_backend", MemoryStore())
    monkeypatch.setattr(chat.question_cache_service, "is_cacheable", lambda **kwargs: False)
    monkeypatch.setattr(chat.rag_service, "retrieve", lambda *args, **kwargs: RetrievalResult(context="", chunks=[]))

    async def academic(**kwargs):
        return "academic"

    async def suggestions(**kwargs):
        return []

    monkeypatch.setattr(chat.intent_classify_service, "classify_topic", academic)
    monkeypatch.setattr(chat.suggested_reply_service, "generate", suggestions)

    async def scenario():
        release = asyncio.Event()
        calls = []

        async def provider(*args, **kwargs):
            calls.append(True)
            if len(calls) == 1:
                await release.wait()
                if partial:
                    yield "先画出受力图，标出指向圆心的方向。"
                raise LLMCallError(code="upstream_busy")
            yield "先画受力图，再判断合力的方向。"

        monkeypatch.setattr(chat.llm_service, "stream_response", provider)
        question = {"subject": "物理", "message": "圆周运动如何判断受力", "llm_model": "deepseek-v4-flash"}
        request = Request({"type": "http", "headers": []})

        async def submit(db, user, request_id, **kwargs):
            async def parse(_):
                return ChatRequest(**(question | kwargs), request_id=request_id), None

            monkeypatch.setattr(chat, "_parse_stream_request_payload", parse)
            return await chat.stream_chat_endpoint(request, db, user)

        with factory() as db, factory() as duplicate_db:
            original, duplicate = await asyncio.gather(
                submit(db, student, "failed-attempt"), submit(duplicate_db, student, "failed-attempt"),
            )
            with pytest.raises(HTTPException) as concurrent_new_id:
                await submit(db, student, "double-click-new-id")
            assert concurrent_new_id.value.detail["code"] == "chat_generation_in_progress"
            with pytest.raises(HTTPException) as foreign_resume:
                await chat.resume_chat_request("failed-attempt", request, db, other_student)
            assert foreign_resume.value.status_code == 404
            release.set()
            original_result = await _read_streaming_response(original)
            assert await _read_streaming_response(duplicate) == original_result
            events = _parse_sse(original_result)
            assert events[-1][0] == "error"
            assert all(event != "done" for event, _ in events)
            conversation_id = events[0][1]["conversation_id"]
            original_id = events[0][1]["user_message_id"]
            assert len(calls) == 1
            assert db.get(Message, original_id).delivery_status == "failed"
            assert len(db.scalars(select(LLMUsageEvent)).all()) == int(partial)
            model = db.scalar(select(LLMModelConfig))
            assert chat.llm_quota_service.quota_snapshot_for_user(
                db=db, user=student, model_config=model,
            ).remaining_requests == 2 - int(partial)
            receipt = db.scalar(select(ChatRequestAttempt).where(ChatRequestAttempt.user_id == student.id))
            assert (receipt.status, receipt.user_message_id, receipt.assistant_message_id) == ("failed", original_id, None)

            service.jobs.clear()
            # A refunded request has no usage row to fall back to after losing the cache.
            monkeypatch.setattr(chat.request_replay_service, "store_backend", MemoryStore())
            with pytest.raises(HTTPException) as replay:
                await submit(db, student, "failed-attempt")
            assert replay.value.status_code == 409
            assert replay.value.detail["code"] == "chat_replay_unavailable"
            assert len(calls) == 1
            service.jobs.clear()
            with pytest.raises(HTTPException) as changed_payload:
                await submit(db, student, "failed-attempt", message="圆周运动如何求速度")
            assert changed_payload.value.status_code == 409
            assert changed_payload.value.detail == "Request id already used with different payload"
            assert len(calls) == 1

            # A different authenticated owner with the same request ID has a separate attempt.
            isolated = await submit(db, other_student, "failed-attempt")
            isolated_events = _parse_sse(await _read_streaming_response(isolated))
            assert isolated_events[-1][0] == "done"
            assert isolated_events[0][1]["conversation_id"] != conversation_id

            # An intentional new submission has its own ID and cannot change the prior failure.
            new_attempt = await submit(db, student, "new-attempt", conversation_id=conversation_id)
            assert "event: done" in await _read_streaming_response(new_attempt)
            service.jobs.clear()
            with pytest.raises(HTTPException) as stale:
                await submit(db, student, "failed-attempt")
            assert stale.value.detail["code"] == "chat_replay_unavailable"
            rows = db.scalars(select(Message).where(Message.conversation_id == conversation_id).order_by(Message.id)).all()
            assert [(row.role, row.delivery_status) for row in rows] == [
                (MessageRole.USER, "failed"), (MessageRole.USER, "completed"), (MessageRole.ASSISTANT, "completed"),
            ]
            assert [row.request_id for row in db.scalars(
                select(LLMUsageEvent).where(LLMUsageEvent.user_id == student.id).order_by(LLMUsageEvent.id)
            )] == (["failed-attempt"] if partial else []) + ["new-attempt"]
            assert chat.llm_quota_service.quota_snapshot_for_user(
                db=db, user=student, model_config=model,
            ).remaining_requests == 1 - int(partial)
            assert len(calls) == 3

            # Even losing both volatile stores after settlement must not recreate it.
            monkeypatch.setattr(chat.request_replay_service, "store_backend", MemoryStore())
            monkeypatch.setattr(chat.llm_quota_service, "store", MemoryStore())
            service.jobs.clear()
            with pytest.raises(HTTPException) as settled:
                await submit(db, student, "failed-attempt")
            assert settled.value.detail["code"] == "chat_replay_unavailable"
            assert len(calls) == 3

    asyncio.run(scenario())


def test_terminal_update_targets_its_message_when_attempts_share_turn():
    factory = _build_session_factory()
    student = _create_student(factory)
    with factory() as db:
        conversation = Conversation(student_id=student.id, subject="物理")
        db.add(conversation)
        db.flush()
        original, newer = [
            Message(
                conversation_id=conversation.id, role=MessageRole.USER, content=content,
                delivery_status="pending", turn_index=1,
            )
            for content in ("原问题", "新一次提交")
        ]
        db.add_all([original, newer])
        db.commit()
        chat._set_user_message_delivery_status(db, message_id=original.id, delivery_status="failed")
        assert original.delivery_status == "failed"
        assert newer.delivery_status == "pending"


def test_unconfirmed_persisted_attempt_is_not_restarted(monkeypatch):
    from hashlib import sha256

    factory = _build_session_factory()
    student = _create_student(factory)
    monkeypatch.setattr(chat, "background_chat_service", BackgroundChatService())
    payload = ChatRequest(subject="物理", message="圆周运动如何判断受力", request_id="unconfirmed")

    async def parse(request):
        return payload, None

    async def unexpected(*args, **kwargs):
        pytest.fail("unconfirmed request reached generation")

    monkeypatch.setattr(chat, "_parse_stream_request_payload", parse)
    monkeypatch.setattr(chat, "stream_chat", unexpected)

    async def scenario():
        with factory() as db:
            legacy_json = payload.model_dump_json(exclude={
                "retry_of", "retry_image_message_id", "explicit_model", "question_input_origin",
            })
            db.add(ChatRequestAttempt(
                user_id=student.id, request_id_hash=sha256(payload.request_id.encode()).hexdigest(),
                fingerprint=sha256(legacy_json.encode()).hexdigest(), status="running",
            ))
            db.commit()
            request = Request({"type": "http", "headers": []})
            with pytest.raises(HTTPException) as retry:
                await chat.stream_chat_endpoint(request, db, student)
            assert retry.value.detail["code"] == "chat_replay_unavailable"
            assert (await chat.stop_chat_request(payload.request_id, db, student))["editable"] is False
            assert db.scalars(select(LLMUsageEvent)).all() == []
            assert db.scalars(select(Message)).all() == []

    asyncio.run(scenario())


@pytest.mark.parametrize(("partial", "retry_fails", "image_form"), [
    (False, False, None),
    (False, False, "explicit"),
    (False, False, "legacy"),
    (False, False, "legacy-image-only"),
    (False, True, None),
    (True, False, None),
])
def test_explicit_retry_requires_confirmed_rejection_and_reuses_question(monkeypatch, tmp_path, partial, retry_fails, image_form):
    with_image = image_form is not None
    factory = _build_session_factory()
    student = _create_student(factory)
    other_student = _create_student(factory)
    _create_request_count_model(factory, model_key="deepseek-v4-flash", limit=2)
    monkeypatch.setattr(chat.llm_service, "_session_factory", factory)
    monkeypatch.setattr(chat.llm_quota_service, "store", MemoryStore())
    monkeypatch.setattr(chat.request_replay_service, "store_backend", MemoryStore())
    monkeypatch.setattr(chat, "background_chat_service", BackgroundChatService())
    monkeypatch.setattr(chat.question_cache_service, "is_cacheable", lambda **kwargs: False)
    monkeypatch.setattr(chat.rag_service, "retrieve", lambda *args, **kwargs: RetrievalResult(context="", chunks=[]))
    monkeypatch.setattr(chat.chat_attachment_service, "base_dir", tmp_path)
    image = _make_test_image_bytes() if with_image else None
    image_reads = []

    async def understand(**kwargs):
        image_reads.append(kwargs["image_bytes"])
        return ImageUnderstandingResult(
            filter_text="圆周运动的受力分析", prompt_summary="题图给出一个做圆周运动的物体。",
            ocr_raw_text="圆周运动", confidence_level="high", source="ocr", must_short_circuit=False,
        )

    monkeypatch.setattr(chat.chat_image_understanding_service, "understand", understand)

    async def academic(**kwargs):
        return "academic"

    async def suggestions(**kwargs):
        return []

    monkeypatch.setattr(chat.intent_classify_service, "classify_topic", academic)
    monkeypatch.setattr(chat.suggested_reply_service, "generate", suggestions)

    async def scenario():
        calls = []

        async def provider(*args, **kwargs):
            calls.append(True)
            if len(calls) == 1 or retry_fails:
                if partial:
                    yield "先画好受力图，标出指向圆心的方向。"
                raise LLMCallError(code="upstream_busy", rejected_before_output=True)
            yield "先画受力图，再判断合力的方向。"

        monkeypatch.setattr(chat.llm_service, "stream_response", provider)
        base = {
            "subject": "物理",
            "message": "" if image_form == "legacy-image-only" else "圆周运动如何判断受力",
            "llm_model": "deepseek-v4-flash",
            "deep_reasoning": False,
        }

        async def post(user, request_id, *, upload=None, as_json=False, extra_parts=(), **kwargs):
            payload = {**base, **kwargs, "request_id": request_id}
            if as_json:
                encoded = httpx.Request("POST", "http://testserver/api/chat/stream", json=payload)
            else:
                parts = [
                    (key, (None, str(value).lower() if isinstance(value, bool) else str(value)))
                    for key, value in payload.items() if value is not None
                ]
                parts.extend(extra_parts)
                if upload is not None:
                    parts.append(("image", ("fixture.png", upload, "image/png")))
                encoded = httpx.Request("POST", "http://testserver/api/chat/stream", files=parts)

            async def receive():
                return {"type": "http.request", "body": encoded.read()}

            request = Request(
                {"type": "http", "headers": [(name.lower(), value) for name, value in encoded.headers.raw]},
                receive,
            )
            try:
                with factory() as db:
                    return await chat.stream_chat_endpoint(request, db, user)
            finally:
                await request.close()

        first = _parse_sse(await _read_streaming_response(await post(student, "original", upload=image)))
        original_message_id = first[0][1]["user_message_id"]
        image_message_id = original_message_id if with_image else None
        legacy_params = dict(conversation_id=first[0][1]["conversation_id"], retry_of="original")
        params = legacy_params
        if image_form == "explicit":
            params = {**legacy_params, "retry_image_message_id": image_message_id}
        draft = ChatRetryCheck(
            conversation_id=params["conversation_id"], message=base["message"], image_message_id=image_message_id,
        )

        def check(user=student, candidate=draft, request_id="original"):
            with factory() as db:
                return chat.check_chat_retry(request_id, candidate, db, user)

        assert bool(first[-1][1].get("retry_allowed")) is not partial

        # A fresh worker has neither the active stream nor the replay cache.
        chat.background_chat_service.jobs.clear()
        chat.request_replay_service.store_backend = MemoryStore()
        with pytest.raises(HTTPException) as foreign_check:
            check(user=other_student)
        assert foreign_check.value.status_code == 404
        with pytest.raises(HTTPException) as foreign:
            await post(other_student, "foreign-retry", **params)
        assert foreign.value.status_code == 404
        if partial:
            with pytest.raises(HTTPException) as unsafe:
                check()
            assert unsafe.value.status_code == 409
            with pytest.raises(HTTPException) as denied:
                await post(student, "partial-retry", **params)
            assert denied.value.status_code == 409
            assert len(calls) == 1
            return

        ordinary_retry = {
            "user_message_id": original_message_id, "original_role_id": None,
            "original_role_display_name": None, "role_retry_status": "none",
        }
        assert check() == ordinary_retry
        assert len(calls) == 1
        for update in (
            {"message": "不同的问题"},
            {"conversation_id": draft.conversation_id + 1},
            {"image_message_id": None if with_image else original_message_id},
        ):
            with pytest.raises(HTTPException) as mismatched:
                check(candidate=draft.model_copy(update=update))
            assert mismatched.value.status_code == 409
        with pytest.raises(HTTPException) as unknown:
            check(request_id="old-no-receipt")
        assert unknown.value.status_code == 404
        with pytest.raises(HTTPException) as missing_receipt:
            await post(student, "missing-receipt", **(legacy_params | {"retry_of": "old-no-receipt"}))
        assert missing_receipt.value.status_code == 404

        with factory() as db:
            parent = chat._chat_attempt(db, student.id, "original")
            parent.updated_at = datetime.now(UTC) - timedelta(days=1)
            db.commit()
        with pytest.raises(HTTPException) as expired:
            check()
        assert expired.value.status_code == 409
        with pytest.raises(HTTPException) as expired_post:
            await post(student, "expired-retry", **legacy_params)
        assert expired_post.value.status_code == 409
        with factory() as db:
            parent = chat._chat_attempt(db, student.id, "original")
            parent.updated_at = datetime.now(UTC)
            parent.status = "failed"
            db.commit()
        with pytest.raises(HTTPException) as timeout:
            check()
        assert timeout.value.status_code == 409
        with pytest.raises(HTTPException) as unknown_result:
            await post(student, "unknown-result-retry", **legacy_params)
        assert unknown_result.value.status_code == 409
        with factory() as db:
            parent = chat._chat_attempt(db, student.id, "original")
            parent.status = "retryable"
            newer = Message(
                conversation_id=draft.conversation_id, role=MessageRole.USER,
                content="下一条问题", turn_index=99, delivery_status="failed",
            )
            db.add(newer)
            db.commit()
            newer_id = newer.id
        with pytest.raises(HTTPException) as superseded:
            check()
        assert superseded.value.status_code == 409
        with factory() as db:
            db.delete(db.get(Message, newer_id))
            db.commit()

        with pytest.raises(HTTPException) as changed:
            await post(student, "changed", **(params | {"message": "不同的问题"}))
        assert changed.value.status_code == 409
        if with_image:
            with pytest.raises(HTTPException) as wrong_conversation:
                await post(student, "wrong-conversation", **(legacy_params | {"conversation_id": draft.conversation_id + 1}))
            assert wrong_conversation.value.status_code == 409
            with pytest.raises(HTTPException) as conflicting_ref:
                await post(student, "conflicting-ref", **legacy_params, retry_image_message_id=original_message_id + 1)
            assert conflicting_ref.value.status_code == 409
            with pytest.raises(HTTPException) as null_ref:
                await post(student, "null-ref", **legacy_params, retry_image_message_id=None, as_json=True)
            assert null_ref.value.status_code == 409
            with pytest.raises(HTTPException) as duplicate_ref:
                await post(
                    student, "duplicate-ref", **legacy_params,
                    retry_image_message_id=original_message_id,
                    extra_parts=(("retry_image_message_id", (None, str(original_message_id + 1))),),
                )
            assert duplicate_ref.value.status_code == 422
            with pytest.raises(HTTPException) as replacement:
                await post(student, "replacement", **legacy_params, upload=image)
            assert replacement.value.status_code == 422
            with factory() as db:
                attachment = db.scalar(select(ChatMessageAttachment).where(
                    ChatMessageAttachment.message_id == original_message_id,
                ))
                path = chat.chat_attachment_service.resolve_path(attachment.storage_key)
                attachment.owner_student_id = other_student.id
                db.commit()
            with pytest.raises(HTTPException) as wrong_owner:
                await post(student, "wrong-owner", **legacy_params)
            assert wrong_owner.value.status_code == 409
            with factory() as db:
                attachment = db.scalar(select(ChatMessageAttachment).where(
                    ChatMessageAttachment.message_id == original_message_id,
                ))
                attachment.owner_student_id = student.id
                db.commit()
            path.unlink()
            with pytest.raises(HTTPException) as missing:
                await post(student, "missing-file", **legacy_params)
            assert missing.value.status_code == 409
            path.write_bytes(_make_test_image_bytes(color="black"))
            with pytest.raises(HTTPException) as changed_file:
                await post(student, "changed-file", **legacy_params)
            assert changed_file.value.status_code == 409
            path.write_bytes(image)
        assert len(calls) == 1
        with factory() as db:
            assert len(db.scalars(select(ChatRequestAttempt)).all()) == 1
            assert len(db.scalars(select(Message)).all()) == 1
            assert not db.scalars(select(LLMUsageEvent)).all()

        def full_queue():
            raise chat.QueueFullError()

        with monkeypatch.context() as queue_full:
            queue_full.setattr(chat.queue_service, "ensure_available", full_queue)
            with pytest.raises(HTTPException) as unavailable:
                await post(student, "confirmed-retry", **params)
        assert unavailable.value.status_code == 503
        assert unavailable.value.detail["code"] == "chat_queue_admission_refused"
        assert check() == ordinary_retry
        with factory() as db:
            assert len(db.scalars(select(ChatRequestAttempt)).all()) == 1
            assert len(db.scalars(select(Message)).all()) == 1
            assert not db.scalars(select(LLMUsageEvent)).all()
        assert len(calls) == 1

        concurrent_params = params
        if with_image:
            concurrent_params = legacy_params if image_form == "explicit" else {
                **legacy_params, "retry_image_message_id": original_message_id,
            }
        retries = await asyncio.gather(
            post(student, "confirmed-retry", **params),
            post(student, "racing-retry", **concurrent_params),
            return_exceptions=True,
        )
        assert isinstance(retries[0], StreamingResponse)
        assert isinstance(retries[1], HTTPException) and retries[1].status_code in {409, 429}
        retry = retries[0]
        duplicate = await post(student, "confirmed-retry", **params)
        retry_sse = await _read_streaming_response(retry)
        assert await _read_streaming_response(duplicate) == retry_sse
        result = _parse_sse(retry_sse)
        assert result[0][1]["user_message_id"] == original_message_id
        assert result[-1][0] == ("error" if retry_fails else "done")
        chat.background_chat_service.jobs.clear()
        if not retry_fails:
            replay = await post(student, "confirmed-retry", **params)
            assert _parse_sse(await _read_streaming_response(replay))[-1][0] == "done"
            with pytest.raises(HTTPException) as already_successful:
                await post(student, "retry-successful", **(legacy_params | {"retry_of": "confirmed-retry"}))
            assert already_successful.value.status_code == 409
        with pytest.raises(HTTPException) as already_retried:
            check()
        assert already_retried.value.status_code == 409
        with pytest.raises(HTTPException) as consumed:
            await post(student, "duplicate-with-new-id", **params)
        assert consumed.value.status_code == 409
        assert len(calls) == 2
        with factory() as db:
            attempts = db.scalars(select(ChatRequestAttempt).order_by(ChatRequestAttempt.id)).all()
            assert [(item.status, item.user_message_id) for item in attempts] == [
                ("retryable", original_message_id), ("retryable" if retry_fails else "completed", original_message_id),
            ]
            assert attempts[1].previous_attempt_id == attempts[0].id
            assert len(db.scalars(select(Message).where(Message.role == MessageRole.USER)).all()) == 1
            usage = db.scalars(select(LLMUsageEvent)).all()
            assert [item.request_id for item in usage] == ([] if retry_fails else ["confirmed-retry"])
            assert sum(item.request_count for item in usage) == (0 if retry_fails else 1)
            attachments = db.scalars(select(ChatMessageAttachment)).all()
            assert [item.message_id for item in attachments] == ([original_message_id] if with_image else [])
            assert image_reads == ([image, image] if with_image else [])

    asyncio.run(scenario())


@pytest.mark.parametrize('with_image', [False, True])
def test_stopped_unanswered_question_is_replaced_and_answered_in_same_turn(monkeypatch, tmp_path, with_image):
    factory = _build_session_factory()
    student = _create_student(factory)
    other_student = _create_student(factory)
    monkeypatch.setattr(chat, 'background_chat_service', BackgroundChatService())
    monkeypatch.setattr(chat.rag_service, 'retrieve', lambda *a, **k: RetrievalResult(context='', chunks=[]))
    monkeypatch.setattr(chat.request_replay_service, 'store_backend', MemoryStore())
    monkeypatch.setattr(chat.question_cache_service, 'is_cacheable', lambda **k: False)
    monkeypatch.setattr(chat.chat_attachment_service, 'base_dir', tmp_path)
    prompts = []
    image_bytes = _make_test_image_bytes() if with_image else None
    image_reads = []

    async def understand(**kwargs):
        image_reads.append(kwargs['image_bytes'])
        return ImageUnderstandingResult(
            filter_text='圆周运动的受力分析', prompt_summary='题图给出一个做圆周运动的物体。',
            ocr_raw_text='圆周运动', confidence_level='high', source='ocr', must_short_circuit=False,
        )

    monkeypatch.setattr(chat.chat_image_understanding_service, 'understand', understand)

    async def academic_topic(**kwargs):
        return 'academic'

    async def suggestions(**kwargs):
        return []

    async def scenario():
        provider_started = asyncio.Event()
        release = asyncio.Event()

        async def provider(messages, fallback_text):
            prompts.append(str(messages))
            provider_started.set()
            await release.wait()
            yield '先画出受力示意图，再判断合力的方向。'

        monkeypatch.setattr(chat.intent_classify_service, 'classify_topic', academic_topic)
        monkeypatch.setattr(chat.llm_service, 'stream_response', provider)
        monkeypatch.setattr(chat.suggested_reply_service, 'generate', suggestions)

        async def submit(db, user, payload, image=None):
            async def parse(request):
                return payload, image
            monkeypatch.setattr(chat, '_parse_stream_request_payload', parse)
            return await chat.stream_chat_endpoint(Request({'type': 'http', 'headers': []}), db, user)

        with factory() as db:
            original = ChatRequest(subject='物理', message='圆周运东怎样判断受力？', request_id='typo')
            image = UploadFile(BytesIO(image_bytes), filename='question.png', headers=Headers({'content-type': 'image/png'})) if image_bytes else None
            response = await submit(db, student, original, image)
            assert 'event: meta' in await anext(response.body_iterator)
            await provider_started.wait()
            result = await chat.stop_chat_request('typo', db, student)
            await response.body_iterator.aclose()
            assert result['editable']
            original_id = result['message_id']

        with factory() as db:
            corrected = ChatRequest(
                subject='物理', message='圆周运动怎样判断受力？', request_id='corrected',
                conversation_id=result['conversation_id'], edit_message_id=original_id,
            )
            with pytest.raises(HTTPException) as forbidden:
                await submit(db, other_student, corrected)
            assert forbidden.value.status_code == 404
            release.set()
            response = await submit(db, student, corrected)
            assert 'event: done' in await _read_streaming_response(response)
            assert not (await chat.stop_chat_request('corrected', db, student))['editable']
            with pytest.raises(HTTPException) as answered:
                await submit(db, student, corrected.model_copy(update={'request_id': 'edit-answered'}))
            assert answered.value.status_code == 409

        with factory() as db:
            rows = list(db.scalars(select(Message).order_by(Message.id)))
            assert [row.role for row in rows] == [MessageRole.USER, MessageRole.ASSISTANT]
            assert rows[0].id == original_id and rows[0].content == corrected.message
            assert rows[0].delivery_status == 'completed'
            assert rows[0].turn_index == rows[1].turn_index == 1
            assert corrected.message in prompts[-1] and original.message not in prompts[-1]
            if with_image:
                assert rows[0].attachment.original_filename == 'question.png'
                assert image_reads == [image_bytes, image_bytes]
                assert len(list(tmp_path.rglob('*.png'))) == 1

    asyncio.run(scenario())


def test_done_is_durable_before_suggestions_and_replays_without_cache(monkeypatch):
    factory = _build_session_factory()
    student, other = _create_student(factory), _create_student(factory)
    key = "deepseek-v4-flash"
    _create_request_count_model(factory, model_key=key, limit=2)
    service = BackgroundChatService()
    replay_store = MemoryStore()
    monkeypatch.setattr(chat, "background_chat_service", service)
    monkeypatch.setattr(chat.llm_service, "_session_factory", factory)
    monkeypatch.setattr(chat.llm_quota_service, "store", MemoryStore())
    monkeypatch.setattr(chat.request_replay_service, "store_backend", replay_store)
    monkeypatch.setattr(chat.question_cache_service, "is_cacheable", lambda **kwargs: False)
    monkeypatch.setattr(chat.rag_service, "retrieve", lambda *args, **kwargs: RetrievalResult(context="", chunks=[]))
    calls = []

    async def academic(*args, **kwargs):
        return "academic"

    async def provider(*args, **kwargs):
        calls.append(True)
        yield "先画受力图，再判断合力方向。"

    async def suggestions(**kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(chat.intent_classify_service, "classify_topic", academic)
    monkeypatch.setattr(chat.llm_service, "stream_response", provider)
    monkeypatch.setattr(chat, "_generate_suggested_replies", suggestions)
    payload = ChatRequest(subject="物理", message="圆周运动如何判断受力", request_id="switch", llm_model=key)

    async def parse(request):
        return payload.model_copy(), None

    monkeypatch.setattr(chat, "_parse_stream_request_payload", parse)

    async def scenario():
        request = Request({"type": "http", "headers": []})
        with factory() as db:
            response = await chat.stream_chat_endpoint(request, db, student)
        async for frame in response.body_iterator:
            if frame.startswith("event: done\n"):
                break
        await response.body_iterator.aclose()
        with factory() as db:
            attempt = chat._chat_attempt(db, student.id, payload.request_id)
            assert attempt.status == "completed"
            original = db.get(Message, attempt.user_message_id)
            assert original.delivery_status == "completed"
            conversation_id = original.conversation_id
            usage = db.scalars(select(LLMUsageEvent)).one()
            assert (usage.request_id, usage.message_id, usage.request_count) == (
                payload.request_id, attempt.assistant_message_id, 1,
            )
        await service.shutdown()
        assert not any(frame.startswith("event: error\n") for frame in service.jobs[(student.id, payload.request_id)].frames)
        monkeypatch.setattr(chat, "background_chat_service", BackgroundChatService())

        async def resume(user):
            with factory() as db:
                return await chat.resume_chat_request(payload.request_id, request, db, user)

        async def assert_replay(response):
            events = _parse_sse(await _read_streaming_response(response))
            assert [event for event, _ in events] == ["meta", "done"]
            assert events[0][1]["conversation_id"] == conversation_id

        # A previous-version running row is replayable only with a matching success receipt.
        with factory() as db:
            chat._chat_attempt(db, student.id, payload.request_id).status = "running"
            db.commit()
        await assert_replay(await resume(student))
        monkeypatch.setattr(chat.request_replay_service, "store_backend", MemoryStore())
        with pytest.raises(HTTPException) as unconfirmed:
            await resume(student)
        assert unconfirmed.value.status_code == 404
        with factory() as db:
            chat._chat_attempt(db, student.id, payload.request_id).status = "completed"
            db.commit()

        await assert_replay(await resume(student))
        with factory() as db:
            await assert_replay(await chat.stream_chat_endpoint(request, db, student))
        # Simulate another process so this probe uses the durable ownership/deletion check.
        chat.background_chat_service.jobs.clear()
        with pytest.raises(HTTPException) as foreign:
            await resume(other)
        assert foreign.value.status_code == 404
        with factory() as db:
            db.get(Conversation, conversation_id).deleted_by_student_at = datetime.now(UTC)
            db.commit()
        with pytest.raises(HTTPException) as deleted:
            await resume(student)
        assert deleted.value.status_code == 404
        with factory() as db:
            assert len(db.scalars(select(LLMUsageEvent)).all()) == 1
            assert len(db.scalars(select(Message)).all()) == 2
        assert len(calls) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["missing", "unknown"])
def test_unsettled_answer_remains_readable_without_generation_or_accounting_retry(monkeypatch, failure):
    factory = _build_session_factory()
    student, other = _create_student(factory), _create_student(factory)
    key = "deepseek-v4-flash"
    _create_request_count_model(factory, model_key=key, limit=3)
    quota_store = MemoryStore()
    replay_store = MemoryStore()
    monkeypatch.setattr(chat, "background_chat_service", BackgroundChatService())
    monkeypatch.setattr(chat.llm_service, "_session_factory", factory)
    monkeypatch.setattr(chat.llm_quota_service, "store", quota_store)
    monkeypatch.setattr(chat.request_replay_service, "store_backend", replay_store)
    monkeypatch.setattr(chat.question_cache_service, "is_cacheable", lambda **kwargs: False)
    monkeypatch.setattr(chat.rag_service, "retrieve", lambda *args, **kwargs: RetrievalResult(context="", chunks=[]))
    calls = []
    outcomes = []

    async def academic(*args, **kwargs):
        return "academic"

    async def provider(*args, **kwargs):
        calls.append(True)
        yield "先画受力图，再判断合力方向。"

    async def suggestions(**kwargs):
        return []

    monkeypatch.setattr(chat.intent_classify_service, "classify_topic", academic)
    monkeypatch.setattr(chat.llm_service, "stream_response", provider)
    monkeypatch.setattr(chat, "_generate_suggested_replies", suggestions)
    monkeypatch.setattr(chat, "finish_topic_audit", lambda attempt, outcome: outcomes.append((outcome, attempt["_quota_settlement"])))
    payload = ChatRequest(subject="物理", message="圆周运动如何判断受力", request_id="unconfirmed-bill", llm_model=key)

    async def parse(request):
        return payload.model_copy(), None

    monkeypatch.setattr(chat, "_parse_stream_request_payload", parse)

    async def scenario():
        request = Request({"type": "http", "headers": []})

        async def submit():
            with factory() as db:
                return await chat.stream_chat_endpoint(request, db, student)

        async def resume(user=student):
            with factory() as db:
                return await chat.resume_chat_request(payload.request_id, request, db, user)

        async def assert_unsettled(reply):
            events = _parse_sse(await _read_streaming_response(reply))
            assert [event for event, _ in events] == ["meta", "chunk", "error"]
            assert "先画受力图" in events[1][1]["content"]
            assert events[-1][1]["code"] == chat.QUOTA_SETTLEMENT_CODE
            assert not events[-1][1].get("retry_allowed")
            return events[0][1]["conversation_id"]

        reconcile = quota_store.reconcile_quota

        def reject(reservation_key, actual):
            if failure == "unknown":
                # A lost reply can hide a settlement Redis already applied.
                assert reconcile(reservation_key, actual).allowed
                raise TimeoutError("settlement reply lost")
            quota_store._quota_reservations.pop(reservation_key)
            return reconcile(reservation_key, actual)

        with monkeypatch.context() as broken_store:
            broken_store.setattr(quota_store, "reconcile_quota", reject)
            viewers = await asyncio.gather(submit(), submit())
            conversation_id = await assert_unsettled(viewers[0])
            assert await assert_unsettled(viewers[1]) == conversation_id

        assert len(outcomes) == 1
        outcome, quota_evidence = outcomes[0]
        assert outcome == "unsettled"
        assert quota_evidence == {
            "billing_mode": "request_count", "reserved_amount": 1, "source": "request_count", "total_tokens": 0,
            "reason": "Quota settlement refused" if failure == "missing" else "Quota settlement result unknown",
        }
        monkeypatch.setattr(chat, "background_chat_service", BackgroundChatService())
        monkeypatch.setattr(chat.request_replay_service, "store_backend", MemoryStore())
        assert await assert_unsettled(await resume()) == conversation_id
        assert await assert_unsettled(await submit()) == conversation_id
        with pytest.raises(HTTPException) as foreign:
            await resume(other)
        assert foreign.value.status_code == 404

        with factory() as db:
            attempt = chat._chat_attempt(db, student.id, payload.request_id)
            assert attempt.status == "unsettled"
            history = chat.get_conversation(conversation_id, db, student)
            assert [(item.role, item.delivery_status) for item in history.messages] == [
                (MessageRole.USER, "unsettled"), (MessageRole.ASSISTANT, "unsettled"),
            ]
            assert history.messages[0].content == payload.message
            assert chat._assistant_message_for_turn(db, conversation_id, 1) is None
            assert not db.scalars(select(LLMUsageEvent)).all()
            assert len(db.scalars(select(Message)).all()) == 2
            with pytest.raises(HTTPException) as not_retryable:
                chat.check_chat_retry(
                    payload.request_id, ChatRetryCheck(conversation_id=conversation_id, message=payload.message),
                    db, student,
                )
            assert not_retryable.value.status_code == 409
        assert len(calls) == 1

    asyncio.run(scenario())
