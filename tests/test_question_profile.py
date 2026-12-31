import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import perf_counter

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from backend.database import Base, get_db
from backend.dependencies import get_current_user
from backend.models.conversation import Conversation, Message, MessageRole
from backend.models.question_profile import QuestionProfileEvidence as Evidence, QuestionProfilePreference as Preference
from backend.models.user import Classroom, User, UserRole
from backend.routers.question_profile import router
from backend.routers.stats import router as stats_router
from backend.services import question_profile_ai as help_ai
from backend.services import question_profile_collector as worker, question_profile_rules as rules
from backend.services import question_profile_service as profiles

BASE_URL = "/api/question-profile/me"


@pytest.fixture
def local(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'question-profile.db'}")

    @event.listens_for(engine, "connect")
    def sqlite(dbapi, _):
        dbapi.execute("PRAGMA journal_mode=WAL")
        dbapi.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory.begin() as db:
        db.add(Classroom(id=1, name="Synthetic class", grade=10))
        db.add_all([
            User(id=i, username=f"synthetic{i}", full_name=f"Test {i}", role=role,
                 classroom_id=1 if role == UserRole.STUDENT else None, password_hash="fixture")
            for i, role in enumerate((UserRole.STUDENT, UserRole.STUDENT, UserRole.ADMIN, UserRole.TEACHER), 1)
        ])

    def get_test_db():
        with factory() as db:
            yield db

    def get_actor(x_actor: int = Header(default=1)):
        with factory() as db:
            return db.get(User, x_actor)

    app = FastAPI()
    app.include_router(router)
    app.include_router(stats_router)
    app.dependency_overrides[get_db] = get_test_db
    app.dependency_overrides[get_current_user] = get_actor
    with TestClient(app) as client:
        yield factory, client
    engine.dispose()


def _configure(client, revision=0, enabled=True):
    return client.put("/api/question-profile/admin/config", headers={"x-actor": "3", "If-Match": str(revision)}, json={
        "enabled": enabled, "subjects": ["物理", "语文"], "classroom_ids": [1],
        "reason_code": "start_pilot" if enabled else "pause_pilot",
    })


def _preference(client, revision=0, enabled=True):
    return client.put(f"{BASE_URL}/preferences", headers={"If-Match": str(revision)}, json={
        "record_enabled": enabled, "notice_version": profiles.NOTICE_VERSION if enabled else None,
    })


def _seed(factory, *, user=1, subject="物理", offset=0, stem=None, utterance="速度方向为什么发生变化？",
          conversation_id=None, suggested=None, status="completed", reply="提示：先比较小球速度，再决定方向。", origin=None):
    now = profiles.now_utc() - timedelta(days=offset)
    word = f"题干：两车在光滑轨道相向而行，甲车速度{stem} m/s。\n我的问题：" if stem else ""
    with factory.begin() as db:
        conv = db.get(Conversation, conversation_id) if conversation_id else None
        if conv is None:
            conv = Conversation(student_id=user, subject=subject)
            db.add(conv)
            db.flush()
        index = db.scalar(select(func.count(Message.id)).where(
            Message.conversation_id == conv.id, Message.role == MessageRole.USER,
        ))
        question = Message(conversation_id=conv.id, role=MessageRole.USER, content=word + utterance,
                           turn_index=index, delivery_status=status, created_at=now)
        db.add(question)
        db.flush()
        assistant = Message(conversation_id=conv.id, role=MessageRole.ASSISTANT, content=reply,
                            turn_index=index, delivery_status=status, suggested_replies=suggested or [], created_at=now)
        db.add(assistant)
        db.flush()
        pref = db.get(Preference, user)
        config = profiles.read_config(db)
        return worker.CompletedTurn(user, conv.id, question.id, assistant.id, subject, 1, now, now,
                                    pref.generation if pref else 0, config.revision, origin=origin)


def _record(factory, pointer):
    assert worker.register(factory, pointer)
    job = worker.claim(factory)
    assert job is not None
    outcome = worker.finish(factory, job, rules.classify(job.text, job.reply, context=job.context))
    assert outcome in {"ready", "abstained"}
    with factory() as db:
        return db.scalar(select(Evidence.id).where(Evidence.user_message_id == pointer.user_message_id))


def _record_at_source(factory, pointer, monkeypatch):
    with monkeypatch.context() as clock:
        clock.setattr(profiles, "now_utc", lambda: pointer.source_at)
        return _record(factory, pointer)


def _enable_history_fixture(local):
    factory, client = local
    assert _configure(client).status_code == 200
    assert _preference(client).status_code == 200
    with factory.begin() as db:
        config = profiles.read_config(db)
        config.changed_at = profiles.now_utc() - timedelta(days=45)
        profiles.record_config(db, config, 3)
        db.get(Preference, 1).record_since = profiles.now_utc() - timedelta(days=45)


def test_closed_default_and_student_only(local):
    factory, client = local
    assert client.get(BASE_URL, params={"subject": "物理"}).json()["status"] == "disabled"
    preferences = client.get(BASE_URL + "/preferences")
    assert preferences.headers["etag"] == '"0"'
    assert preferences.headers["cache-control"] == "no-store"
    assert _preference(client).status_code == 409
    assert _preference(client, enabled=False).status_code == 200
    pointer = _seed(factory)
    assert not worker.register(factory, pointer)
    with factory() as db:
        assert db.scalar(select(func.count(Preference.student_id))) == 0
        assert db.scalar(select(func.count(Evidence.id))) == 0
    for actor in ("3", "4"):
        denied = client.get(BASE_URL + "/evidence", headers={"x-actor": actor}, params={"subject": "物理"})
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"
    assert client.get("/api/question-profile/teacher/students/1").status_code == 404
    assert client.get("/api/question-profile/export").status_code == 404


def test_visible_rows_pagination_origin_and_cross_owner(local):
    factory, client = local
    _enable_history_fixture(local)
    first = _seed(factory, suggested=["速度方向为什么发生变化？"])
    _record(factory, first)
    tagged = _seed(factory, conversation_id=first.conversation_id, origin=(first.assistant_message_id, 0))
    id_tagged = _record(factory, tagged)
    foreign = _seed(factory, origin=(first.assistant_message_id, 0))
    _record(factory, foreign)
    listed = client.get(BASE_URL + "/evidence", params={"subject": "物理", "limit": 1})
    assert listed.status_code == 200
    assert listed.json()["items"][0]["source_status"] == "student_typed_source_unknown"
    cursor = listed.json()["next_cursor"]
    page = client.get(BASE_URL + "/evidence", params={"subject": "物理", "limit": 1, "cursor": cursor})
    assert page.json()["items"][0]["source_status"] == "assistant_option"
    assert set(page.json()["items"][0]) == {
        "id", "occurred_at", "task_label", "actions", "source_status", "uptake_status",
        "revision", "conversation_id", "user_message_id", "correction_code", "can_undo_correction",
    }
    assert client.get(BASE_URL + "/evidence", params={"subject": "语文", "cursor": cursor}).status_code == 422
    assert client.get(BASE_URL + "/evidence", params={"subject": "物理", "cursor": cursor},
                      headers={"x-actor": "2"}).status_code == 422
    for action in (client.patch, client.delete):
        kwargs = {"json": {"action": "correct", "reason_code": "wrong_source"}} if action == client.patch else {}
        assert action(f"{BASE_URL}/evidence/{id_tagged}", headers={"If-Match": "1", "x-actor": "2"}, **kwargs).status_code == 404
    assert not worker.register(factory, tagged)


def test_summary_deduplicates_task_and_recomputes_after_correction(local, monkeypatch):
    factory, client = local
    _enable_history_fixture(local)
    pointers = [_seed(factory, stem=stem, offset=offset) for stem, offset in [("+2", 1), ("＋ 2", 2), ("3", 3), ("5", 9)]]
    ids = [_record_at_source(factory, pointer, monkeypatch) for pointer in pointers]

    def summary():
        return client.get(BASE_URL, params={"subject": "物理"}).json()

    result = summary()
    assert result["distinct_tasks"] == 3
    assert result["known_tasks"] == 3
    assert result["status"] == "ready"
    assert result["observations"][0]["supporting_tasks"] == 3
    correction = {"action": "correct", "reason_code": "wrong_source"}
    path = f"{BASE_URL}/evidence/{ids[-1]}"
    result = client.patch(path, headers={"If-Match": '"1"'}, json=correction)
    assert result.status_code == 200
    assert result.headers["etag"] == '"2"'
    assert result.json()["source_status"] == "student_disputed"
    assert result.json()["actions"] == ["追问原因或依据"]
    assert summary()["status"] == "collecting"
    assert client.patch(path, headers={"If-Match": "1"}, json=correction).json()["revision"] == 2
    assert client.patch(path, headers={"If-Match": "1"}, json={"action": "undo_correction"}).status_code == 409
    assert client.patch(path, headers={"If-Match": "2"}, json={"action": "undo_correction"}).status_code == 200
    assert summary()["status"] == "ready"


def test_distinct_non_overlapping_comparison_windows_and_expiry(local, monkeypatch):
    factory, client = local
    _enable_history_fixture(local)
    for i, offset in enumerate((1, 3, 5, 14, 17, 26), 1):
        _record_at_source(factory, _seed(factory, stem=str(i), offset=offset), monkeypatch)
    expired = _record_at_source(factory, _seed(factory, stem="7", offset=27), monkeypatch)
    with factory.begin() as db:
        db.get(Evidence, expired).expires_at = profiles.now_utc() - timedelta(seconds=1)
    assert not worker.register(factory, _seed(factory, stem="8", offset=29))
    body = client.get(BASE_URL, params={"subject": "物理"}).json()
    assert body["distinct_tasks"] == 6
    comparison = body["observations"][0]["comparison"]
    assert comparison == {
        "previous": {"known_tasks": 3, "supporting_tasks": 3},
        "recent": {"known_tasks": 3, "supporting_tasks": 3},
    }
    worker.QuestionProfileCollector(factory)._purge()
    with factory() as db:
        assert db.scalar(select(func.count(Evidence.id))) == 6


def test_lease_optout_delete_and_conversation_visibility(local):
    factory, client = local
    _enable_history_fixture(local)
    published = _seed(factory, stem="8")
    row_id = _record(factory, published)
    pending = _seed(factory, stem="9")
    assert worker.register(factory, pending)
    job = worker.claim(factory)
    assert job is not None
    assert client.delete(f"{BASE_URL}/evidence", headers={"If-Match": "1"}).status_code == 422
    assert client.delete(f"{BASE_URL}/evidence?subject=语文&scope=all", headers={"If-Match": "1"}).status_code == 422
    assert client.delete(f"{BASE_URL}/evidence?subject=物理", headers={"If-Match": "1"}).status_code == 204
    assert client.delete(f"{BASE_URL}/evidence?subject=物理", headers={"If-Match": "1"}).status_code == 204
    assert worker.finish(factory, job, rules.classify(job.text, job.reply, context=job.context)) == "lost"
    assert not worker.register(factory, pending)
    assert client.delete(f"{BASE_URL}/evidence/{row_id}", headers={"If-Match": "1"}).status_code == 404
    live = _seed(factory, stem="10")
    live_id = _record(factory, live)
    with factory.begin() as db:
        db.get(Conversation, live.conversation_id).deleted_by_student_at = profiles.now_utc()
    assert client.get(f"{BASE_URL}/evidence?subject=物理").json()["items"] == []
    assert client.patch(f"{BASE_URL}/evidence/{live_id}", headers={"If-Match": "1"},
                        json={"action": "correct", "reason_code": "wrong_context"}).status_code == 404
    assert _configure(client, revision=1, enabled=False).status_code == 200
    assert _preference(client, revision=2, enabled=False).status_code == 200
    assert client.delete(f"{BASE_URL}/evidence?scope=all", headers={"If-Match": "3"}).status_code == 422
    assert client.delete(f"{BASE_URL}/evidence?scope=all&generation=1", headers={"If-Match": "3"}).status_code == 409
    assert client.delete(f"{BASE_URL}/evidence?scope=all&generation=2", headers={"If-Match": "3"}).status_code == 204
    assert client.delete(f"{BASE_URL}/evidence?scope=all&generation=2", headers={"If-Match": "3"}).status_code == 204
    with factory() as db:
        assert db.scalar(select(func.count(Evidence.id))) == 0
        assert db.get(Preference, 1).generation == 3


def test_single_delete_lost_claim_and_sqlite_foreign_keys(local):
    factory, client = local
    _enable_history_fixture(local)
    pointer = _seed(factory)
    evidence_id = _record(factory, pointer)
    with factory.begin() as db:
        assert db.scalar(text("PRAGMA foreign_keys")) == 1
        db.get(Evidence, evidence_id).state = "pending"
        db.get(Evidence, evidence_id).next_attempt_at = profiles.now_utc() - timedelta(seconds=1)
    job = worker.claim(factory)
    path = f"{BASE_URL}/evidence/{evidence_id}"
    assert client.delete(path, headers={"If-Match": "1"}).status_code == 204
    assert client.delete(path, headers={"If-Match": "1"}).status_code == 204
    assert worker.finish(factory, job, rules.classify(job.text, job.reply, context=job.context)) == "lost"
    assert not worker.register(factory, pointer)
    with factory.begin() as db:
        row = db.get(Evidence, evidence_id)
        assert row.state == "suppressed" and row.evidence_json is None and row.origin_ref is None
        db.delete(db.get(Message, pointer.assistant_message_id))
    with factory() as db:
        assert db.get(Evidence, evidence_id) is None


def test_registered_job_restarts_with_fresh_lease_and_cannot_double_insert(local):
    factory, client = local
    _enable_history_fixture(local)
    pointer = _seed(factory)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: worker.register(factory, pointer), range(2)))
    assert results.count(True) == 1
    old = worker.claim(factory)
    with factory.begin() as db:
        db.get(Evidence, old.evidence_id).lease_until = profiles.now_utc() - timedelta(seconds=1)
    current = worker.claim(factory)
    assert old.lease_token != current.lease_token
    assert current.evidence_id == old.evidence_id
    extracted = rules.classify(current.text, current.reply, context=current.context)
    assert worker.finish(factory, old, extracted) == "lost"
    assert worker.finish(factory, current, extracted) == "ready"
    assert worker.finish(factory, current, extracted) == "lost"


def test_authorization_and_sqlite_busy_leave_answer_independent(local):
    factory, client = local
    _enable_history_fixture(local)
    pending = _seed(factory)
    collector = worker.QuestionProfileCollector(factory)
    collector.snapshot, collector.pilot_size = collector.refresh()
    params = dict(
        student_id=1, conversation_id=pending.conversation_id,
        user_message_id=pending.user_message_id, assistant_message_id=pending.assistant_message_id,
        subject="物理", classroom_id=1, started_at=pending.started_at,
    )
    with factory() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        start = perf_counter()
        for _ in range(worker.QUEUE_CAPACITY + 1):
            collector.offer(**params)
        delta = perf_counter() - start
        assert delta < .050
        assert collector.counters["queue_full"] == 1
        with pytest.raises(OperationalError):
            worker.register(factory, pending)
        db.rollback()
    assert _configure(client, revision=1, enabled=False).status_code == 200
    assert not worker.register(factory, collector.queue.get_nowait())
    assert collector.status() is None


def test_lifespan_collector_reads_only_enabled_pilot(local):
    factory, client = local
    _enable_history_fixture(local)
    pointer = _seed(factory)

    async def exercise():
        collector = worker.QuestionProfileCollector(factory)
        task = asyncio.create_task(collector.run())
        try:
            async with asyncio.timeout(5):
                while not collector.admits(1, 1):
                    await asyncio.sleep(.01)
                collector.offer(
                    student_id=1, conversation_id=pointer.conversation_id,
                    user_message_id=pointer.user_message_id, assistant_message_id=pointer.assistant_message_id,
                    subject="物理", classroom_id=1, started_at=pointer.started_at,
                )
                while not collector.counters["ready"]:
                    await asyncio.sleep(.01)
            assert collector.counters["queued"] == 1
            assert len(collector.delays) == 1
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


def test_existing_stats_exports_omit_question_evidence(local):
    from io import BytesIO

    from openpyxl import load_workbook

    factory, client = local
    _enable_history_fixture(local)
    _record(factory, _seed(factory, utterance="隐私合成标识甲乙丙的速度变化为什么出现？"))
    for actor in ("3", "4"):
        blob = client.get("/api/stats/export?format=xlsx", headers={"x-actor": actor})
        assert blob.status_code == 200
        workbook = load_workbook(BytesIO(blob.content), read_only=True)
        for sheet in workbook:
            for cells in sheet.values:
                for value in cells:
                    assert "隐私合成标识甲乙丙" not in str(value)
                    assert "提问记录" not in str(value)
        workbook.close()


def test_profile_reads_recheck_a_switch_that_changes_during_response(local, monkeypatch):
    factory, client = local
    _enable_history_fixture(local)
    _record(factory, _seed(factory))
    render = profiles.summarize_row

    def close_pilot_after_loading(row):
        with factory.begin() as db:
            config = profiles.read_config(db)
            config.enabled = False
            config.revision += 1
            config.changed_at = profiles.now_utc()
            profiles.record_config(db, config, 3)
        return render(row)

    monkeypatch.setattr(profiles, "summarize_row", close_pilot_after_loading)
    response = client.get(BASE_URL + "/evidence?subject=物理")
    assert response.status_code == 200 and response.json() == {"items": [], "next_cursor": None}
    assert client.get(BASE_URL + "?subject=物理").json()["status"] == "disabled"
    assert client.patch(BASE_URL + "/evidence/1", headers={"If-Match": "1"},
                        json={"action": "correct", "reason_code": "wrong_source"}).status_code == 404
    assert client.delete(BASE_URL + "/evidence?scope=all&generation=1",
                         headers={"If-Match": "1"}).status_code == 204


def test_paused_retry_metadata_expires_at_seven_days_without_changing_normal_evidence(local, monkeypatch):
    factory, client = local
    _enable_history_fixture(local)
    normal = _record_at_source(factory, _seed(factory, offset=8), monkeypatch)
    failing = _seed(factory)
    assert worker.register(factory, failing)
    job = worker.claim(factory)
    assert job is not None
    assert worker.finish(factory, job, None) == "retry"
    timestamp = profiles.now_utc()
    with factory.begin() as db:
        pending = db.get(Evidence, job.evidence_id)
        pending.created_at = timestamp - timedelta(days=7)
        pending.updated_at = timestamp - timedelta(minutes=3)
        db.get(Evidence, normal).created_at = timestamp - timedelta(days=8)
        pending.attempts = 2
    assert _configure(client, revision=1, enabled=False).status_code == 200
    with factory.begin() as db:
        profiles.purge_expired(db, timestamp - timedelta(microseconds=1))
    with factory() as db:
        assert db.get(Evidence, job.evidence_id) is not None
    with factory.begin() as db:
        profiles.purge_expired(db, timestamp)
    with factory() as db:
        assert db.get(Evidence, job.evidence_id) is None
        assert db.get(Evidence, normal).state == "ready"
        assert db.get(Message, failing.user_message_id).content is not None
    with factory.begin() as db:
        profiles.purge_expired(db, timestamp + timedelta(days=1))
    with factory() as db:
        assert db.get(Evidence, job.evidence_id) is None
        assert db.get(Evidence, normal).state == "ready"
    assert _configure(client, revision=2, enabled=True).status_code == 200
    assert worker.claim(factory) is None
    assert not worker.register(factory, failing)
    rows = client.get(BASE_URL + "/evidence", params={"subject": "物理"}).json()["items"]
    assert [row["id"] for row in rows] == [normal]


@pytest.mark.parametrize("operation", ["claim", "finish", "reclaim"])
@pytest.mark.parametrize("offset_us", [-1, 0, 1_000_000])
def test_retry_retention_is_enforced_without_waiting_for_purge(local, monkeypatch, operation, offset_us):
    factory, client = local
    _enable_history_fixture(local)
    first_registered = profiles.now_utc() - timedelta(days=7)
    cutoff = first_registered + timedelta(days=7)
    clock = [first_registered]
    monkeypatch.setattr(profiles, "now_utc", lambda: clock[0])
    pointer = _seed(factory)
    assert worker.register(factory, pointer)
    first = worker.claim(factory)
    assert first is not None
    assert worker.finish(factory, first, None) == "retry"
    if operation == "reclaim":
        clock[0] = cutoff - worker.LEASE - timedelta(microseconds=1)
        crashed = worker.claim(factory)
        assert crashed is not None and crashed.evidence_id == first.evidence_id
    clock[0] = cutoff - timedelta(microseconds=1)
    with factory.begin() as db:
        profiles.purge_expired(db, clock[0])
    with factory() as db:
        assert db.get(Evidence, first.evidence_id) is not None

    job = worker.claim(factory) if operation == "finish" else None
    clock[0] = cutoff + timedelta(microseconds=offset_us)
    if operation in {"claim", "reclaim"}:
        job = worker.claim(factory)
        if offset_us >= 0:
            assert job is None
    if operation == "reclaim":
        extracted = rules.classify(crashed.text, crashed.reply, context=crashed.context)
        assert worker.finish(factory, crashed, extracted) == "lost"
    if job is not None:
        extracted = rules.classify(job.text, job.reply, context=job.context)
        assert worker.finish(factory, first, extracted) == "lost"
        assert worker.finish(factory, job, extracted) == ("ready" if offset_us < 0 else "lost")
        assert worker.finish(factory, job, extracted) == "lost"

    def check_reads():
        rows = client.get(BASE_URL + "/evidence", params={"subject": "物理"}).json()["items"]
        assert [row["id"] for row in rows] == ([first.evidence_id] if offset_us < 0 else [])
        summary = client.get(BASE_URL, params={"subject": "物理"}).json()
        assert (summary["updated_at"] is not None) == (offset_us < 0)

    check_reads()
    for delta in (timedelta(days=1), timedelta(days=1)):
        clock[0] = cutoff + delta
        with factory.begin() as db:
            profiles.purge_expired(db, clock[0])
    assert not worker.register(factory, pointer)
    assert not worker.register(factory, worker.CompletedTurn(
        pointer.student_id, pointer.conversation_id, pointer.user_message_id, pointer.assistant_message_id,
        pointer.subject, pointer.classroom_id, pointer.started_at, clock[0], pointer.generation,
        pointer.config_revision,
    ))
    with factory() as db:
        row = db.get(Evidence, first.evidence_id)
        assert (row.state if row else None) == ("ready" if offset_us < 0 else None)
        assert db.get(Message, pointer.user_message_id).delivery_status == "completed"
        assert db.get(Message, pointer.assistant_message_id).delivery_status == "completed"
    check_reads()


def test_summary_stops_showing_retry_metadata_at_cutoff_before_cleanup(local, monkeypatch):
    factory, client = local
    _enable_history_fixture(local)
    cutoff = profiles.now_utc()
    clock = [cutoff - profiles.RETRY_RETENTION]
    monkeypatch.setattr(profiles, "now_utc", lambda: clock[0])
    pointer = _seed(factory)
    assert worker.register(factory, pointer)
    job = worker.claim(factory)
    assert job is not None
    assert worker.finish(factory, job, None) == "retry"

    clock[0] = cutoff - timedelta(microseconds=1)
    with factory.begin() as db:
        profiles.purge_expired(db, clock[0])
    before = client.get(BASE_URL, params={"subject": "物理"}).json()
    assert before["status"] == "collecting" and before["updated_at"] is not None

    clock[0] = cutoff
    with factory() as db:
        assert db.get(Evidence, job.evidence_id) is not None
    assert client.get(BASE_URL + "/evidence", params={"subject": "物理"}).json()["items"] == []
    expired = client.get(BASE_URL, params={"subject": "物理"}).json()
    assert expired["status"] == "no_evidence" and expired["updated_at"] is None
    with factory.begin() as db:
        profiles.purge_expired(db, clock[0])
        assert db.get(Evidence, job.evidence_id) is None
        assert db.get(Message, pointer.user_message_id).delivery_status == "completed"
        assert db.get(Message, pointer.assistant_message_id).delivery_status == "completed"
    assert client.get(BASE_URL, params={"subject": "物理"}).json() == expired


def test_summary_excludes_multiple_expired_states_before_ordering_and_limit(local, monkeypatch):
    factory, client = local
    _enable_history_fixture(local)
    timestamp = profiles.now_utc()
    normal = _record_at_source(factory, _seed(factory, offset=8, stem="8"), monkeypatch)
    clock = [timestamp - profiles.RETRY_RETENTION]
    monkeypatch.setattr(profiles, "now_utc", lambda: clock[0])
    monkeypatch.setattr(profiles, "MAX_SUMMARY_ROWS", 2)
    for state in ("pending", "running", "failed"):
        pointer = _seed(factory)
        assert worker.register(factory, pointer)
        with factory.begin() as db:
            row = db.scalar(select(Evidence).where(Evidence.user_message_id == pointer.user_message_id))
            row.state = state
            row.attempts = 1
            row.updated_at = timestamp + timedelta(seconds=1)

    clock[0] += timedelta(days=1)
    active = _seed(factory)
    assert worker.register(factory, active)
    with factory.begin() as db:
        row = db.scalar(select(Evidence).where(Evidence.user_message_id == active.user_message_id))
        row.attempts = 1
        db.get(Evidence, normal).updated_at = clock[0] - timedelta(days=2)
        row.updated_at = clock[0]
    active_updated = profiles.iso_utc(clock[0])

    clock[0] = timestamp
    result = client.get(BASE_URL, params={"subject": "物理"}).json()
    assert result["status"] == "collecting"
    assert result["updated_at"] == active_updated
    assert result["coverage_truncated"] is False
    assert result["distinct_tasks"] == 1
    listed = client.get(BASE_URL + "/evidence", params={"subject": "物理"}).json()["items"]
    assert [row["id"] for row in listed] == [normal]


def test_retry_source_receipt_requires_scope_and_preserves_no_old_generation(local, monkeypatch):
    from backend.routers import question_profile as profile_routes

    factory, client = local
    _enable_history_fixture(local)
    collector = worker.QuestionProfileCollector(factory)
    monkeypatch.setattr(profile_routes, "question_profile_collector", collector)
    option = "速度方向为什么发生变化？"
    parent = _seed(factory, suggested=[option])
    attempt = _seed(factory, conversation_id=parent.conversation_id, utterance=option, status="failed")
    parameters = dict(student_id=1, classroom_id=1, started_at=attempt.started_at,
                      conversation_id=attempt.conversation_id, user_message_id=attempt.user_message_id)
    origin = (parent.assistant_message_id, 0)
    with factory.begin() as db:
        cfg = profiles.read_config(db)
        cfg.subjects = ["物理"]
        profiles.record_config(db, cfg, 3)
    collector.snapshot, collector.pilot_size = collector.refresh()
    assert collector.admits(1, 1)
    with factory() as db:
        collector.remember_retry_origin(db, request_id="other-subject", subject="语文", origin=origin, **parameters)
        assert not collector._retry_origins
        collector.remember_retry_origin(db, request_id="not-matched", subject="物理",
                                        origin=(parent.assistant_message_id, 7), **parameters)
        assert not collector._retry_origins
        collector.remember_retry_origin(db, request_id="qualified", subject="物理", origin=origin, **parameters)
        assert collector.retry_origin(db, request_id="qualified", subject="物理", **parameters) == origin
        assert collector.retry_origin(db, request_id="qualified", subject="物理", **parameters) is None
        collector.remember_retry_origin(db, request_id="before-withdraw", subject="物理", origin=origin, **parameters)
        assert collector._retry_origins
    assert _preference(client, revision=1, enabled=False).status_code == 200
    assert not collector._retry_origins
    assert _preference(client, revision=2, enabled=True).status_code == 200
    collector.snapshot, collector.pilot_size = collector.refresh()
    with factory() as db:
        collector.remember_retry_origin(db, request_id="stale", subject="物理", origin=origin, **parameters)
        assert not collector._retry_origins


def test_profile_side_effect_guard_does_not_consume_cancellation():
    collector = worker.QuestionProfileCollector()
    with pytest.raises(asyncio.CancelledError):
        with collector.isolated_chat_hook():
            raise asyncio.CancelledError
    assert collector.counters["chat_hook_failed"] == 0
def test_captured_context_matches_offline_same_message_and_excludes_future_reply(local):
    from dataclasses import replace

    factory, client = local
    _enable_history_fixture(local)
    task = "邻居在借阅单上写下了一行字，没有留下自己的名字。"
    typed = f"题干：{task}\n我的问题：谁写的？"
    with_prior = _seed(factory, subject="语文", utterance=typed, reply="提示：先看谁曾在借阅单上写字。")
    _record(factory, with_prior)
    now = _seed(factory, subject="语文", conversation_id=with_prior.conversation_id, utterance=typed)
    with factory.begin() as db:
        # A future completion time on a preceding stored row cannot become known at target time.
        prior = db.scalar(select(Evidence).where(Evidence.user_message_id == with_prior.user_message_id))
        prior.source_at = now.started_at + timedelta(seconds=1)
    assert worker.register(factory, now)
    job = worker.claim(factory)
    assert job.context.task_text == task
    assert job.context.prior_hint == "" and not job.context.prior_hint_seen
    online = rules.classify(job.text, job.reply, context=job.context)["segments"][0]
    offline = rules.classify(typed, "", context=rules.Context("语文"))["segments"][0]
    fields = ("labels", "anchor_source", "specificity", "mechanism", "reasoning_observed", "provenance", "request_goal", "uptake")
    assert [online[k] for k in fields] == [offline[k] for k in fields]
    assert online["specificity"] == "context_resolved"
    assert rules.classify("谁写的？", job.reply, context=replace(job.context, task_text=""))[
        "segments"
    ][0]["specificity"] == "ambiguous"


def test_attachment_source_requires_a_current_verified_task_snapshot(local):
    from dataclasses import replace
    import json

    from backend.models.conversation import ChatMessageAttachment

    factory, client = local
    _enable_history_fixture(local)
    task = "邻居在借阅单上写下了一行字，没有留下自己的名字。"
    turn = _seed(factory, subject="语文", utterance="谁写的？")
    with factory.begin() as db:
        attachment = ChatMessageAttachment(
            message_id=turn.user_message_id, owner_student_id=1,
            storage_key="fixture/no-file-needed", original_filename="fixture.png",
            mime_type="image/png", file_size=20, sha256="0" * 64, ocr_confidence=.92,
            understanding_json=json.dumps({"question_text": task, "_chat_context": {"confidence": "high", "task_status": "ready"}}),
        )
        db.add(attachment)
    assert worker.register(factory, replace(turn, image_anchor=True))
    job = worker.claim(factory)
    assert job.context.has_image and job.context.task_source == "verified_image"
    evidence = rules.classify(job.text, job.reply, context=job.context)
    assert evidence["segments"][0]["anchor_source"] == "verified_image"
    assert evidence["segments"][0]["reasoning_observed"] == []
    with factory.begin() as db:
        db.get(Message, turn.user_message_id).attachment.ocr_confidence = .25
    assert worker.finish(factory, job, evidence) == "retry"


AI_TEXT = "甲车碰撞后的速度数值我想现在就看到。"


def _ai_reply(**overrides):
    return json.dumps({"request_goal": "answer_requested", "confidence": "high", "evidence": AI_TEXT, **overrides})


def _ai_segment(factory, turn):
    with factory() as db:
        row = db.scalar(select(Evidence).where(Evidence.user_message_id == turn.user_message_id))
        return row.evidence_json["segments"][0] if row and row.evidence_json else None


def test_ai_classifier_sends_only_current_text_and_preserves_rule_fields(local):
    factory, client = local
    _enable_history_fixture(local)
    enabled_since = profiles.now_utc()
    turn = _seed(factory, utterance=AI_TEXT, reply="这里是本机测试答复，不发给分类器。")
    baseline = _seed(factory, utterance=AI_TEXT, reply="这里是本机测试答复，不发给分类器。")
    assert worker.register(factory, turn)
    requests, authorizations = [], []

    def authorize(_db, row, question):
        assert row.student_id == turn.student_id and question.id == turn.user_message_id
        authorizations.append(question.id)
        return "fixture-verified-source-and-consent"

    async def complete(receive):
        messages = receive()
        assert receive() is None
        requests.append(messages)
        # A writer can acquire SQLite's lock while the client is running.
        with worker._write_session(factory) as db:
            assert db.scalar(select(Evidence.attempts)) == 1
        return _ai_reply()

    ai = help_ai.HelpGoalAI(enabled_since, authorize, complete)
    collector = worker.QuestionProfileCollector(factory, help_goal_ai=ai)
    assert asyncio.run(collector._process_job())[0] == "ready"
    assert requests == [[{"role": "system", "content": help_ai.PROMPT}, {"role": "user", "content": AI_TEXT}]]
    assert authorizations == [turn.user_message_id, turn.user_message_id]

    assert worker.register(factory, baseline)
    assert asyncio.run(worker.QuestionProfileCollector(factory)._process_job())[0] == "abstained"
    assert worker.question_profile_collector.help_goal_ai is None
    previous = _ai_segment(factory, baseline)
    result = _ai_segment(factory, turn)
    assert previous["request_goal"] == "unknown"
    assert result.pop("request_goal") == "answer_requested"
    assert result.pop("request_goal_method") == help_ai.METHOD
    assert result["confidence_by_field"].pop("request_goal") == "high"
    assert result["field_spans"].pop("request_goal") == [[0, len(AI_TEXT)]]
    assert result.pop("abstain_reason") is None
    previous.pop("request_goal")
    assert previous.pop("abstain_reason") == "unresolved_request"
    assert result == previous
    items = client.get(f"{BASE_URL}/evidence?subject=物理").json()["items"]
    assert items[0]["actions"] == ["请求结论"]
    assert AI_TEXT not in json.dumps(items, ensure_ascii=False)
    assert "request_goal_method" not in items[0]


@pytest.mark.parametrize("reason", ["no_permission", "old", "image", "attachment", "button", "followup",
                                  "reported", "multiline", "known_rule", "paused_before_call"])
def test_ai_classifier_withholds_ineligible_payloads(local, monkeypatch, reason):
    from dataclasses import replace

    from backend.models.conversation import ChatMessageAttachment

    factory, client = local
    _enable_history_fixture(local)
    enabled_since = profiles.now_utc()
    prior = _seed(factory, suggested=[AI_TEXT]) if reason in {"button", "followup"} else None
    message = {
        "known_rule": "只给一点提示，我继续算甲车速度。",
        "multiline": AI_TEXT + "\n还有一个问题。",
        "reported": f"同学说：「{AI_TEXT}」",
    }.get(reason, AI_TEXT)
    turn = _seed(factory, utterance=message, conversation_id=prior.conversation_id if prior else None,
                 origin=(prior.assistant_message_id, 0) if reason == "button" else None)
    if reason == "old":
        enabled_since = turn.started_at + timedelta(microseconds=1)
    if reason == "image":
        turn = replace(turn, image_anchor=True)
    if reason == "attachment":
        with factory.begin() as db:
            db.add(ChatMessageAttachment(message_id=turn.user_message_id, owner_student_id=1,
                                         storage_key="fixture/unused", original_filename="fixture.png",
                                         mime_type="image/png", file_size=20, sha256="0" * 64))
    assert worker.register(factory, turn)
    if reason == "paused_before_call":
        original_claim = worker.claim

        def claim_then_pause(db_factory):
            job = original_claim(db_factory)
            assert _preference(client, revision=1, enabled=False).status_code == 200
            return job

        monkeypatch.setattr(worker, "claim", claim_then_pause)
    requests = []

    async def complete(receive):
        if (messages := receive()) is not None:
            requests.append(messages)
        return _ai_reply()

    ai = help_ai.HelpGoalAI(enabled_since, lambda *_: None if reason == "no_permission" else "receipt", complete)
    asyncio.run(worker.QuestionProfileCollector(factory, help_goal_ai=ai)._process_job())
    assert requests == []
    assert "request_goal_method" not in (_ai_segment(factory, turn) or {})


@pytest.mark.parametrize("raw", [
    _ai_reply(confidence="limited"), _ai_reply(request_goal="unknown"), _ai_reply(request_goal=[]),
    _ai_reply(request_goal="made_up"), _ai_reply(evidence="甲车"),
    _ai_reply(evidence="模型补写的依据"), _ai_reply(labels=[]),
    "not json", "null", "```json\n" + _ai_reply() + "\n```",
    _ai_reply()[:-1] + ', "confidence": "high"}',
])
def test_ai_classifier_discards_invalid_output_without_a_second_attempt(local, raw):
    factory, client = local
    _enable_history_fixture(local)
    enabled_since = profiles.now_utc()
    turn = _seed(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)
    requests = []

    async def complete(receive):
        requests.append(receive())
        return raw

    ai = help_ai.HelpGoalAI(enabled_since, lambda *_: "receipt", complete)
    collector = worker.QuestionProfileCollector(factory, help_goal_ai=ai)
    assert asyncio.run(collector._process_job())[0] == "abstained"
    assert asyncio.run(collector._process_job()) == (None, None)
    assert len(requests) == 1
    assert _ai_segment(factory, turn)["request_goal"] == "unknown"
    assert client.get(f"{BASE_URL}/evidence?subject=物理").json()["items"] == []


@pytest.mark.parametrize("reason", ["permission_revoked", "permission_replaced", "paused", "pilot_off",
                                  "delete_one", "delete_subject", "delete_all", "delete_conversation",
                                  "lease_reclaimed", "timeout", "error"])
def test_ai_classifier_discards_late_or_revoked_goal(local, monkeypatch, reason):
    factory, client = local
    _enable_history_fixture(local)
    enabled_since = profiles.now_utc()
    turn = _seed(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)
    permission, calls, completed = "fixture-permission", [], []
    with factory() as db:
        evidence_id = db.scalar(select(Evidence.id))

    async def complete(receive):
        nonlocal permission
        calls.append(receive())
        if reason == "permission_revoked":
            permission = None
        elif reason == "permission_replaced":
            permission = "new-consent-generation"
        elif reason == "paused":
            assert _preference(client, revision=1, enabled=False).status_code == 200
        elif reason == "pilot_off":
            assert _configure(client, revision=1, enabled=False).status_code == 200
        elif reason.startswith("delete_") and reason != "delete_conversation":
            scope = {"delete_one": f"/{evidence_id}", "delete_subject": "?subject=物理",
                     "delete_all": "?scope=all&generation=1"}[reason]
            assert client.delete(f"{BASE_URL}/evidence{scope}", headers={"If-Match": "1"}).status_code == 204
        elif reason == "delete_conversation":
            with factory.begin() as db:
                db.get(Conversation, turn.conversation_id).deleted_by_student_at = profiles.now_utc()
        elif reason == "lease_reclaimed":
            with factory.begin() as db:
                db.get(Evidence, evidence_id).lease_until = profiles.now_utc() - timedelta(seconds=1)
            assert (await collector._process_job())[0] == "abstained"
        elif reason == "timeout":
            # Even a client that catches cancellation cannot turn a timeout into evidence.
            with pytest.raises(asyncio.CancelledError):
                await asyncio.sleep(10)
        elif reason == "error":
            completed.append(reason)
            raise RuntimeError("fake client failed")
        completed.append(reason)
        return _ai_reply()

    monkeypatch.setattr(help_ai, "TIMEOUT_SECONDS", .01 if reason == "timeout" else 10)
    ai = help_ai.HelpGoalAI(enabled_since, lambda *_: permission, complete)
    collector = worker.QuestionProfileCollector(factory, help_goal_ai=ai)
    outcome, _ = asyncio.run(collector._process_job())
    assert outcome in {"lost", "abstained"}
    assert asyncio.run(collector._process_job()) == (None, None)
    assert len(calls) == 1
    assert completed == [reason]
    assert (_ai_segment(factory, turn) or {}).get("request_goal", "unknown") == "unknown"
    assert client.get(f"{BASE_URL}/evidence?subject=物理").json()["items"] == []


@pytest.mark.parametrize("reason", ["pause", "delete"])
def test_ai_withholds_text_when_permission_changes_while_fake_client_queues(local, reason):
    factory, client = local
    _enable_history_fixture(local)
    enabled_since = profiles.now_utc()
    turn = _seed(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)
    with factory() as db:
        evidence_id = db.scalar(select(Evidence.id))
    payloads, authorizations = [], []

    def authorize(*_):
        authorizations.append("checked")
        return "receipt"

    async def run():
        queued, resume = asyncio.Event(), asyncio.Event()

        async def complete(receive):
            queued.set()
            await resume.wait()
            payloads.append(receive())
            return _ai_reply()

        ai = help_ai.HelpGoalAI(enabled_since, authorize, complete)
        collector = worker.QuestionProfileCollector(factory, help_goal_ai=ai)
        task = asyncio.create_task(collector._process_job())
        try:
            await asyncio.wait_for(queued.wait(), timeout=1)
            assert payloads == authorizations == []
            if reason == "pause":
                assert _preference(client, revision=1, enabled=False).status_code == 200
            else:
                response = client.delete(f"{BASE_URL}/evidence/{evidence_id}", headers={"If-Match": "1"})
                assert response.status_code == 204
        finally:
            resume.set()
        assert (await task)[0] == "lost"

    asyncio.run(run())
    assert payloads == [None]
    assert authorizations == []
    assert _ai_segment(factory, turn) is None


@pytest.mark.parametrize("received_before_timeout", [True, False])
def test_ai_timeout_returns_while_cancellation_is_delayed(local, monkeypatch, received_before_timeout):
    factory, _ = local
    _enable_history_fixture(local)
    enabled_since = profiles.now_utc()
    turns = [_seed(factory, utterance=AI_TEXT) for _ in range(3)]
    calls = []

    async def run():
        release, cancelling = asyncio.Event(), asyncio.Event()

        async def complete(receive):
            calls.append("started")
            if len(calls) > 1:
                assert receive() is not None
                return _ai_reply()
            if received_before_timeout:
                assert receive() is not None
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelling.set()
                await release.wait()
            assert receive() is None
            return _ai_reply()

        ai = help_ai.HelpGoalAI(enabled_since, lambda *_: "receipt", complete)
        collector = worker.QuestionProfileCollector(factory, help_goal_ai=ai)
        monkeypatch.setattr(help_ai, "TIMEOUT_SECONDS", 0.05)
        assert worker.register(factory, turns[0])
        first = asyncio.create_task(collector._process_job())
        try:
            await asyncio.wait_for(cancelling.wait(), timeout=1)
            done, _ = await asyncio.wait((first,), timeout=1)
            assert first in done
            assert first.result()[0] == "abstained"
            assert _ai_segment(factory, turns[0])["request_goal"] == "unknown"
            assert worker.register(factory, turns[1])
            assert (await collector._process_job())[0] == "abstained"
            assert calls == ["started"]
            assert _ai_segment(factory, turns[1])["request_goal"] == "unknown"
        finally:
            release.set()
            await first
        assert await collector._ai_task is None
        assert _ai_segment(factory, turns[0])["request_goal"] == "unknown"
        monkeypatch.setattr(help_ai, "TIMEOUT_SECONDS", 2)
        assert worker.register(factory, turns[2])
        assert (await collector._process_job())[0] == "ready"
        assert await collector._process_job() == (None, None)
        assert calls == ["started", "started"]

    asyncio.run(run())


def test_role_followups_skip_capture_even_when_verified_option_looks_like_new_task(local):
    factory, _ = local
    _enable_history_fixture(local)
    explicit_new = "新问题：为什么把轨道换成斜面后要重新画受力图？"
    for role_snapshot in ({"applied": True, "role_id": 1}, {"applied": False, "rewritten": True}):
        old = _seed(factory, suggested=[explicit_new])
        with factory.begin() as db:
            db.get(Message, old.assistant_message_id).agent_role_snapshot = role_snapshot
        assert not worker.register(factory, old)
        followup = _seed(factory, conversation_id=old.conversation_id, utterance="速度方向为什么发生变化？")
        assert not worker.register(factory, followup)

        old = _seed(factory, suggested=[explicit_new])
        with factory.begin() as db:
            db.get(Message, old.assistant_message_id).agent_role_snapshot = role_snapshot
        option = _seed(factory, conversation_id=old.conversation_id, utterance=explicit_new, origin=(old.assistant_message_id, 0))
        assert not worker.register(factory, option)

        old = _seed(factory)
        with factory.begin() as db:
            db.get(Message, old.assistant_message_id).agent_role_snapshot = role_snapshot
        new = _seed(factory, conversation_id=old.conversation_id, utterance=explicit_new)
        assert worker.register(factory, new)


def test_role_assistant_blocks_two_turn_hint_link_in_claim_and_finish(local, monkeypatch):
    factory, _ = local
    _enable_history_fixture(local)
    prior = _seed(factory, stem=2, offset=1)
    _record_at_source(factory, prior, monkeypatch)
    middle = _seed(factory, conversation_id=prior.conversation_id, utterance="我先在图上画箭头。")
    current = _seed(factory, conversation_id=prior.conversation_id, stem=2)
    assert worker.register(factory, current)
    job = worker.claim(factory)
    assert job is not None and job.prior_hint_id == prior.assistant_message_id
    with factory.begin() as db:
        db.get(Message, middle.assistant_message_id).agent_role_snapshot = {"rewritten": True}
    extracted = {"segments": [{"support_dependency": "after_hint", "uptake": "unknown"}]}
    assert worker.finish(factory, job, extracted) == "retry"
    job = worker.claim(factory)
    assert job is not None and job.prior_hint_id is None
