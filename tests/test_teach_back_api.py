"""Public contract and durable teach-back integration with only synthetic data."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from backend.config import Settings
from backend.database import Base, get_db
from backend.dependencies import get_current_user
from backend.models import Conversation, GuidanceStage, LLMModelConfig, LLMUsageEvent, Message, MessageRole, User, UserRole
from backend.models.teach_back import TeachBackState, TeachBackTurn
from backend.routers import chat
from backend.services import teach_back_policy, teach_back_service, teach_back_stream, llm_quota_service
from backend.services.background_chat_service import BackgroundChatService
from backend.services.llm_quota_service import LLMQuotaService
from backend.services.llm_service import llm_service
from backend.services.store_service import RedisStore
from backend.services.teach_back_quota_service import TEACH_BACK_QUOTA_EPOCH_KEY
from backend.user_notice import CURRENT_USER_NOTICE_VERSION


def frames(response):
    return [(chunk.splitlines()[0][7:], json.loads(chunk.splitlines()[1][6:]))
            for chunk in response.text.strip().split("\n\n") if chunk.startswith("event: ")]


class Lab:
    def __init__(self):
        self.decisions = []
        self.classifications = []
        self.posts = []
        self.gate = None
        self.entered = None
        self.lock = Lock()
        self.requests = 0
        self.report_usage = True

    async def transport(self, request):
        body = json.loads(request.content)
        with self.lock:
            self.posts.append((request.url.host, bool(body.get("stream"))))
            if not body.get("stream"):
                label = self.classifications.pop(0) if self.classifications else "physics"
                if isinstance(label, httpx.Response):
                    return label
                return httpx.Response(200, json={"choices": [{"message": {"content": label}}]})
            self.requests += 1
            result = self.decisions.pop(0) if self.decisions else {
                "action": "probe", "gap": "referent", "evidence": [1], "support": "none",
            }
        if self.entered:
            self.entered.set()
        if self.gate:
            import asyncio

            assert await asyncio.to_thread(self.gate.wait, 6)
        if isinstance(result, httpx.Response):
            return result
        data = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        return httpx.Response(200, text=(
            "data: " + json.dumps({"choices": [{"delta": {"content": data}, "finish_reason": "stop"}]}) + "\n\n"
            + ('data: {"usage":{"prompt_tokens":8,"completion_tokens":7,"total_tokens":15}}\n\n' if self.report_usage else '')
            + "data: [DONE]\n\n"
        ))

    def route(self, suffix=""):
        return f"/api/chat/{self.cid}/teach-back{suffix}"

    def start(self, version=0, target="relation"):
        return self.client.post(self.route(), json={
            "action": "start", "expected_version": version, "anchor_message_id": self.anchor, "target": target,
        })

    def body(self, state, rid="teach-r1", message="我用的关系是质量乘加速度。", **extras):
        return {
            "episode_id": state["episode_id"], "expected_version": state["version"], "request_id": rid,
            "message": message, "llm_model": "fixture-text", "explicit_model": True, **extras,
        }

    def send(self, body):
        return self.client.post(f"/api/chat/stream/teach-back/{self.cid}", json=body)

    def history(self, **kwargs):
        return self.client.get(f"/api/chat/history/{self.cid}", **kwargs)

    def count(self, table):
        with self.sessions() as db:
            return db.scalar(select(func.count()).select_from(table))


@pytest.fixture
def lab(tmp_path, monkeypatch):
    address = os.environ.get("STUDYAGENT_TEST_REDIS_URL")
    if not address:
        pytest.skip("Set STUDYAGENT_TEST_REDIS_URL to an isolated local test Redis")
    engine = create_engine(f"sqlite:///{tmp_path / 'teach-api.sqlite3'}", connect_args={"timeout": 12})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    from backend.models import AccountBillingType, LLMProviderAccount, LLMQuotaPolicy, QuotaBillingMode

    lab = Lab()
    lab.sessions = sessions
    lab.engine = engine
    with sessions.begin() as db:
        users = [
            User(username=f"fixture-{i}", full_name="合成", password_hash="fixture-disabled",
                 role=role, is_active=True, must_change_password=False,
                 user_notice_accepted_version=CURRENT_USER_NOTICE_VERSION)
            for i, role in enumerate([UserRole.STUDENT, UserRole.STUDENT, UserRole.TEACHER, UserRole.ADMIN])
        ]
        db.add_all(users)
        db.flush()
        lab.owner, lab.other, lab.teacher, lab.admin = [user.id for user in users]
        conversation = Conversation(student_id=lab.owner, subject="物理", guidance_stage=GuidanceStage.HINT)
        db.add(conversation)
        db.flush()
        lab.cid = conversation.id
        db.add(Message(conversation_id=lab.cid, role=MessageRole.USER, content="怎样理解式中的各个物理量？", turn_index=0))
        anchor = Message(conversation_id=lab.cid, role=MessageRole.ASSISTANT,
                         content="上一步你写了这个关系。这个式子中的物理量具体指什么？", turn_index=0)
        db.add(anchor)
        db.flush()
        lab.anchor = anchor.id
        for key in ("fixture-text", "fixture-classifier"):
            account = LLMProviderAccount(provider_name="minimax", display_name="合成", api_key="fixture-only",
                                         base_url=f"https://{key}.invalid", account_billing_type=AccountBillingType.TOKEN_PLAN)
            db.add(account)
            db.flush()
            model = LLMModelConfig(model_key=key, display_name=key, provider_account_id=account.id, provider_model=key)
            db.add(model)
            db.flush()
            db.add(LLMQuotaPolicy(model_config_id=model.id, billing_mode=QuotaBillingMode.REQUEST_COUNT,
                                 user_daily_request_limit=5, school_daily_request_limit=10,
                                 provider_rolling_5h_request_limit=20, provider_weekly_request_limit=20))
    lab.store = RedisStore(address, f"teach-api-{uuid4().hex}")
    run_id = lab.store.client.info("server")["run_id"]
    lab.store.set(TEACH_BACK_QUOTA_EPOCH_KEY, run_id)
    settings = Settings(
        CHAT_TEACH_BACK_ENABLED=True, CHAT_TEACH_BACK_STUDENT_IDS=f"{lab.owner},{lab.other}",
        CHAT_TEACH_BACK_MODEL_KEYS="fixture-text", CHAT_TEACH_BACK_CLASSIFIER_KEY="fixture-classifier",
        CHAT_TEACH_BACK_REDIS_RUN_ID=run_id, CHAT_TEACH_BACK_RETRY_MODEL_KEYS="fixture-text",
    )
    lab.settings = settings
    monkeypatch.setattr(teach_back_service, "get_settings", lambda: settings)
    monkeypatch.setattr(teach_back_stream, "get_settings", lambda: settings)
    monkeypatch.setattr(teach_back_service, "store", lab.store)
    for module in (teach_back_service, teach_back_stream, chat):
        monkeypatch.setattr(module, "SessionLocal", sessions)
    monkeypatch.setattr(llm_quota_service, "llm_quota_service", LLMQuotaService(store=lab.store))
    monkeypatch.setattr(llm_service, "_session_factory", sessions)
    client = httpx.AsyncClient(transport=httpx.MockTransport(lab.transport))
    monkeypatch.setattr(llm_service, "_chat_http_client", client)
    jobs = BackgroundChatService()
    for module in (teach_back_stream, chat):
        monkeypatch.setattr(module, "background_chat_service", jobs)
    lab.jobs = jobs

    def db_dep():
        with sessions() as db:
            yield db

    def get_user(x_fixture_id: int = Header(default=lab.owner)):
        with sessions() as db:
            return db.get(User, x_fixture_id)

    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[get_current_user] = get_user
    with TestClient(app) as test_client:
        lab.client = test_client
        yield lab
        test_client.portal.call(client.aclose)
    keys = list(lab.store.client.scan_iter(match=f"{lab.store.prefix}:*"))
    if keys:
        lab.store.client.delete(*keys)
    lab.store.client.close()
    engine.dispose()


def test_a01_a02_a03_a04_default_ownership_and_begin_has_no_dispatch(lab):
    assert "teach_back" in lab.history().json()
    lab.settings.chat_teach_back_enabled = False
    assert "teach_back" not in lab.history().json()
    assert lab.start().status_code == 403
    lab.settings.chat_teach_back_enabled = True
    payload = {"action": "start", "expected_version": 0, "anchor_message_id": lab.anchor, "target": "relation"}
    assert lab.client.post(lab.route(), json=payload, headers={"x-fixture-id": str(lab.other)}).status_code == 404
    for user in (lab.admin, lab.teacher):
        assert lab.client.post(lab.route(), json=payload, headers={"x-fixture-id": str(user)}).status_code == 403
    for field in ("resolved", "is_archived"):
        with lab.sessions.begin() as db:
            setattr(db.get(Conversation, lab.cid), field, True)
        assert lab.start().status_code == 403
        with lab.sessions.begin() as db:
            setattr(db.get(Conversation, lab.cid), field, False)
    start = lab.start().json()
    assert start["available"] and start["mode"] == "listening"
    assert start["allowed_targets"] == ["reason", "relation"]
    assert lab.count(Message) == 2 and lab.count(LLMUsageEvent) == 0 and not lab.posts


def test_a05_a06_a13_a15_a21_isolated_history_usage_and_replay(lab):
    start = lab.start().json()
    first = lab.send(lab.body(start, message="同一质量下，合力不同会使运动状态变化的快慢不同。"))
    result = frames(first)
    assert [event for event, _ in result] == ["meta", "done"], first.text
    done = result[-1][1]
    assert done["content"] == "你刚提到的这个量具体指什么？"
    assert done["mode"] == "waiting"
    lab.client.portal.call(lab.jobs.jobs.clear)
    for _ in range(3):
        assert frames(lab.client.get("/api/chat/stream/teach-r1"))[-1] == result[-1]
    assert lab.requests == 1
    lab.decisions.append({
        "action": "close", "gap": None, "evidence": [1], "support": "reason_and_connection",
        "grounding": {"basis": "question", "reason": "p1", "connection": "s1", "latest": "s1", "withdrawn": []},
    })
    second = lab.send(lab.body(done, "teach-r2", "我说的是物体运动状态变化的快慢。"))
    assert frames(second)[-1][1]["mode"] == "ordinary"
    assert frames(second)[-1][1]["explained"] is True
    detail = lab.history().json()
    assert len(detail["messages"]) == 2 and detail["guidance_stage"] == GuidanceStage.HINT.value
    assert not detail["resolved"] and len(detail["teach_back"]["turns"]) == 2
    assert [turn["explained"] for turn in detail["teach_back"]["turns"]] == [False, True]
    with lab.sessions() as db:
        records = db.scalars(select(LLMUsageEvent).order_by(LLMUsageEvent.id)).all()
        assert [(row.request_count, row.total_tokens, row.message_id) for row in records] == [(1, 15, None), (1, 15, None)]
    assert lab.posts.count(("fixture-text.invalid", True)) == 2
    assert lab.posts.count(("fixture-classifier.invalid", False)) == 4


@pytest.mark.parametrize(
    ("usage_with_tail", "invalid_action"),
    [(False, False), (True, False), (True, True)],
    ids=["separate-usage", "usage-with-tail", "reject-invalid-usage-with-tail"],
)
def test_teaching_stream_handles_final_text_and_usage(lab, usage_with_tail, invalid_action):
    decision = {"action": "probe", "gap": "referent", "evidence": [1], "support": "none"}
    if invalid_action:
        decision["action"] = "invalid"
    text = json.dumps(decision)
    final = {"choices": [{"delta": {"content": text[10:]}, "finish_reason": "stop"}]}
    usage = {"prompt_tokens": 8, "completion_tokens": 7, "total_tokens": 15}
    payloads = [
        {"choices": [{"delta": {"reasoning_content": "HIDDEN_REASONING"}}]},
        {"choices": [{"delta": {"content": "<thi"}}]},
        {"choices": [{"delta": {"content": "nk>HIDDEN_INLINE</think>" + text[:10]}}]},
        final,
    ]
    if usage_with_tail:
        final["usage"] = usage
    else:
        payloads.append({"choices": [], "usage": usage})
    lab.decisions.append(httpx.Response(200, text=(
        "".join(f"data: {json.dumps(item)}\n\n" for item in payloads) + "data: [DONE]\n\n"
    )))

    result = lab.send(lab.body(lab.start().json()))
    assert result.status_code == 200
    assert "HIDDEN_" not in result.text
    events = frames(result)
    if invalid_action:
        assert [event for event, _ in events] == ["meta", "error"]
        assert events[-1][1]["code"] == "teach_back_unverified"
    else:
        assert [event for event, _ in events] == ["meta", "done"]
        assert events[-1][1]["content"] == teach_back_policy.PROBES["referent"]
        assert events[-1][1]["mode"] == "waiting"

    replay = lab.client.get("/api/chat/stream/teach-r1")
    assert frames(replay)[-1] == events[-1]
    assert lab.posts.count(("fixture-text.invalid", True)) == 1
    assert lab.posts.count(("fixture-classifier.invalid", False)) == (1 if invalid_action else 2)
    with lab.sessions() as db:
        charge = db.scalars(select(LLMUsageEvent).where(LLMUsageEvent.source == "teach_back")).one()
        assert (charge.prompt_tokens, charge.completion_tokens, charge.total_tokens) == (8, 7, 15)
        assert not charge.estimated and charge.request_count == (0 if invalid_action else 1)


@pytest.mark.parametrize("dispatched", [False, True])
def test_a22_shutdown_revokes_episodes_without_a_history_read(lab, dispatched):
    with lab.sessions() as db:
        teach_back_service.publish_runtime_policy(db)
    state = lab.start().json()
    existing = frames(lab.send(lab.body(state, "retained-first")))[-1][1]
    assert existing["mode"] == "waiting"
    old_attempt = lab.body(existing, "old-session")

    def disable():
        lab.settings.chat_teach_back_enabled = False
        with lab.sessions() as db:
            teach_back_service.publish_runtime_policy(db)
        with lab.sessions() as db:
            revoked = db.get(TeachBackState, lab.cid)
            assert revoked.mode == "ordinary" and revoked.episode_id is None
            assert revoked.version > existing["version"]
            teach_back_service.guard_ordinary(db, lab.cid)
        # A replica with the previous process settings cannot start a new episode.
        lab.settings.chat_teach_back_enabled = True
        assert lab.start().status_code == 403
        lab.settings.chat_teach_back_enabled = False

    if dispatched:
        lab.entered, lab.gate = Event(), Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(lab.send, old_attempt)
            assert lab.entered.wait(5)
            try:
                disable()
            finally:
                lab.gate.set()
            assert frames(future.result(7))[-1][1]["code"] == "teach_back_stopped"
    else:
        disable()

    blocked = lab.history().json()
    assert not blocked["teach_back"]["available"] and len(blocked["messages"]) == 2
    assert [turn["request_id"] for turn in blocked["teach_back"]["turns"]] == ["retained-first"]
    lab.settings.chat_teach_back_enabled = True
    with lab.sessions() as db:
        teach_back_service.publish_runtime_policy(db)
    reenabled = lab.history().json()["teach_back"]
    assert reenabled["available"] and reenabled["mode"] == "ordinary"
    assert lab.send(lab.body(existing, "obsolete-reentry")).status_code == 409
    assert lab.start(reenabled["version"]).json()["episode_id"] != state["episode_id"]
    replay = frames(lab.client.get("/api/chat/stream/retained-first"))[-1][1]
    assert replay["content"] == existing["content"]
    with lab.sessions() as db:
        usage = db.scalars(select(LLMUsageEvent).order_by(LLMUsageEvent.id)).all()
        assert [row.request_count for row in usage] == ([1, 0] if dispatched else [1])
    assert lab.requests == (2 if dispatched else 1)


@pytest.mark.parametrize(("billing", "reported"), [
    ("token_usage", True), ("token_usage", False), ("free_local", True),
])
def test_a13_explicit_token_or_free_policy_settles_once(lab, billing, reported):
    from backend.models import AccountBillingType, QuotaBillingMode

    lab.report_usage = reported
    with lab.sessions.begin() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == "fixture-text"))
        policy = model.quota_policy
        policy.billing_mode = QuotaBillingMode(billing)
        if billing == "token_usage":
            policy.max_completion_tokens = 128
            policy.user_daily_token_limit = 10_000
            policy.school_daily_token_limit = 10_000
        else:
            model.provider_account.account_billing_type = AccountBillingType.LOCAL
            model.provider_account.base_url = "http://127.0.0.1:12345/v1"
            policy.provider_rolling_5h_request_limit = policy.provider_weekly_request_limit = None

    assert lab.start().status_code == 403
    if billing == "token_usage":
        lab.settings.chat_teach_back_token_model_keys = "fixture-text"
    else:
        lab.settings.chat_teach_back_free_local_model_keys = "fixture-text"
    state = lab.start().json()
    body = lab.body(state, "billing-first")
    response = lab.send(body)
    assert frames(response)[-1][0] == "done", response.text
    assert frames(lab.send(body))[-1] == frames(response)[-1]
    for _ in range(3):
        assert frames(lab.client.get("/api/chat/stream/billing-first"))[-1] == frames(response)[-1]
    assert lab.requests == 1
    with lab.sessions() as db:
        turn = db.scalar(select(TeachBackTurn))
        reservation = teach_back_service.TeachBackReservation.restore(turn.reservation_json)
        row = db.scalars(select(LLMUsageEvent).where(LLMUsageEvent.source == "teach_back")).one()
        assert row.billing_mode == billing and row.request_count == 0
        assert row.estimated is not reported
        assert row.total_tokens == (15 if reported else reservation.reserved_amount)
        student = [item.used for item in lab.store.quota_snapshot(list(reservation.student_school_keys))]
        provider = [item.used for item in lab.store.quota_snapshot(list(reservation.provider_keys))]
        if billing == "token_usage":
            assert student == [row.total_tokens, row.total_tokens] and provider == [1, 1]
        else:
            assert student == provider == []
    assert lab.count(Message) == 2


def test_a07_a09_a10_a11_safe_actions_and_invalid_output(lab):
    state = lab.start().json()
    role = lab.body(state, role_id=5)
    assert lab.send(role).status_code == 422
    lab.decisions.append('{"action":"probe","gap":"referent","evidence":[1],"raw":"unverified SECRET"}')
    response = lab.send(lab.body(state))
    assert "SECRET" not in response.text and "chunk" not in response.text
    assert frames(response)[-1][1]["code"] == "teach_back_unverified"
    assert lab.history().json()["teach_back"]["turns"] == []
    state = lab.history().json()["teach_back"]
    lab.classifications.append("not-a-label")
    assert frames(lab.send(lab.body(state, "unknown-input")))[-1][1]["code"] == "topic_classifier_unavailable"
    state = lab.history().json()["teach_back"]
    lab.classifications.extend(["physics", "not-a-label"])
    assert frames(lab.send(lab.body(state, "unknown-output")))[-1][1]["code"] == "teach_back_unverified"
    state = lab.history().json()["teach_back"]
    for raw, rid in (("最后是不是这个值", "final-one"), ("最后是不是另一个值", "final-two")):
        lab.classifications.append("boundary")
        frames_result = frames(lab.send(lab.body(state, rid, raw)))
        assert frames_result[-1][1]["content"] == teach_back_policy.BOUNDARY
        state = lab.start(frames_result[-1][1]["version"]).json()
    assert lab.requests == 2
    assert lab.history().json()["teach_back"]["turns"] == []


def test_a07_limit_and_duplicate_probe_do_not_repeat(lab):
    state = lab.start().json()
    for index, gap in enumerate(("basis", "link", "referent")):
        lab.decisions.append({"action": "probe", "gap": gap, "evidence": [1], "support": "none"})
        state = frames(lab.send(lab.body(state, f"probe-{index}")))[-1][1]
    assert state["mode"] == "ordinary" and state["content"] == teach_back_policy.PAUSE
    assert lab.requests == 3
    with lab.sessions() as db:
        assert db.scalars(select(LLMUsageEvent.request_count).order_by(LLMUsageEvent.id)).all() == [1, 1, 0]


def test_a12_a14_identical_and_conflicting_ids_late_versions_and_model_disable(lab):
    state = lab.start().json()
    assert lab.send(lab.body(state, llm_model="not-the-selected-model")).status_code == 422
    with lab.sessions.begin() as db:
        db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == "fixture-text")).is_enabled = False
    assert lab.send(lab.body(state)).status_code == 422
    with lab.sessions.begin() as db:
        db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == "fixture-text")).is_enabled = True
    original = lab.body(state)
    accepted = frames(lab.send(original))
    assert frames(lab.send(original))[-1] == accepted[-1]
    assert lab.send({**original, "message": "changed"}).json()["detail"]["code"] == "request_conflict"
    assert lab.send({**original, "request_id": "new-version-race"}).json()["detail"]["code"] == "teach_back_stale"
    assert lab.requests == 1


def test_a16_explicit_confirmed_rejection_single_child_and_unknown_failure(lab):
    state = lab.start().json()
    lab.decisions.append(httpx.Response(429, json={"base_resp": {"status_code": 1002}}))
    body = lab.body(state, "retry-parent")
    result = frames(lab.send(body))[-1][1]
    assert result["retry_allowed"] and lab.count(LLMUsageEvent) == 0
    check = {
        "kind": "teach_back", "conversation_id": lab.cid, "episode_id": result["episode_id"],
        "expected_version": result["version"], "message": body["message"],
    }
    checked = lab.client.post("/api/chat/requests/retry-parent/retry-check", json=check)
    assert checked.status_code == 200 and checked.json()["retry_allowed"], checked.text
    retry = {**body, "request_id": "retry-child", "expected_version": result["version"], "retry_of": "retry-parent"}
    assert frames(lab.send(retry))[-1][0] == "done"
    assert lab.client.post("/api/chat/requests/retry-parent/retry-check", json=check).status_code == 409
    state = lab.history().json()["teach_back"]
    lab.decisions.append(httpx.Response(429, json={}))
    result = frames(lab.send(lab.body(state, "unconfirmed")))[-1][1]
    assert not result["retry_allowed"] and result["code"] == "quota_settlement_unconfirmed"
    assert lab.count(LLMUsageEvent) == 1


def test_a17_a19_exit_races_dispatch_and_authorization(lab):
    state = lab.start().json()
    lab.gate, lab.entered = Event(), Event()
    with ThreadPoolExecutor() as pool:
        future = pool.submit(lab.send, lab.body(state, "racing-exit"))
        assert lab.entered.wait(5)
        active = lab.history().json()["teach_back"]
        assert active["mode"] == "checking" and active["pending_request_id"] == "racing-exit"
        for uid in (lab.other, lab.teacher, lab.admin):
            response = lab.client.get("/api/chat/stream/racing-exit", headers={"x-fixture-id": str(uid)})
            assert response.status_code == 404
        exit_response = lab.client.post(lab.route(), json={
            "action": "exit", "episode_id": active["episode_id"], "expected_version": active["version"],
        })
        assert exit_response.json()["mode"] == "ordinary"
        lab.gate.set()
        result = frames(future.result(7))
    assert result[-1][0] == "error" and "具体指什么" not in str(result)
    assert lab.history().json()["teach_back"]["turns"] == []
    with lab.sessions() as db:
        assert db.scalar(select(LLMUsageEvent.request_count)) == 0
    assert lab.client.delete(f"/api/chat/{lab.cid}").status_code == 200
    assert lab.client.get("/api/chat/stream/racing-exit").status_code == 404


def test_a14_cross_session_sql_admission_only_one_attempt(lab):
    state = lab.start().json()
    from backend.models.schemas import TeachBackSend

    payload = TeachBackSend(**lab.body(state, "persistent-race"))
    gate = Barrier(8, timeout=8)

    def attempt(_):
        with lab.sessions() as db:
            user = db.get(User, lab.owner)
            gate.wait()
            return teach_back_service.admit(db, user, lab.cid, payload)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sum(result.is_new for result in results) == 1
    assert len({result.attempt_id for result in results}) == 1
    assert lab.count(TeachBackTurn) == 1 and lab.requests == 0


def test_a18_kernel_job_loss_recovers_original_durable_settlement(lab, monkeypatch):
    import subprocess
    import sys

    state = lab.start().json()
    body = lab.body(state, "resume-settlement")
    recover = teach_back_stream.recover_settlement
    with monkeypatch.context() as patch:
        patch.setattr(teach_back_stream, "recover_settlement", lambda _attempt: False)
        initial = frames(lab.send(body))[-1]
    assert initial[0] == "error" and initial[1]["code"] == "quota_settlement_unconfirmed"
    assert lab.count(LLMUsageEvent) == 0
    pending = lab.history().json()["teach_back"]
    assert pending["pending_status"] == "unsettled"
    assert [(row["status"], row["content"], row["message"]) for row in pending["turns"]] == [
        ("unsettled", "", ""),
    ]
    with lab.sessions() as db:
        turn = db.scalar(select(TeachBackTurn).where(TeachBackTurn.request_id == body["request_id"]))
        attempt_id = turn.attempt_id
    original = teach_back_service.quota_service()

    def commit_then_lose_reply(attempt):
        with lab.sessions() as db:
            turn = db.get(TeachBackTurn, attempt)
            quote = teach_back_service.TeachBackReservation.restore(turn.reservation_json)
            intent = teach_back_service.TeachBackSettlement(**turn.settlement_json)
        original.settle(quote, intent)
        return False

    with monkeypatch.context() as patch:
        patch.setattr(teach_back_stream, "recover_settlement", commit_then_lose_reply)
        assert frames(lab.client.get("/api/chat/stream/resume-settlement"))[-1][0] == "error"
        assert lab.count(LLMUsageEvent) == 1
    assert teach_back_stream.recover_settlement is recover
    lab.client.portal.call(lab.jobs.jobs.clear)
    worker = """
import sys
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from backend.config import Settings
from backend.services import teach_back_service as study, teach_back_stream as stream
from backend.services.store_service import RedisStore
url, address, prefix, run_id, attempt_id = sys.argv[1:]
sessions = sessionmaker(bind=create_engine(url), expire_on_commit=False)
study.SessionLocal = stream.SessionLocal = sessions
study.store = RedisStore(address, prefix)
settings = Settings(CHAT_TEACH_BACK_REDIS_RUN_ID=run_id)
study.get_settings = lambda: settings
assert stream.recover_settlement(int(attempt_id))
study.store.client.close()
"""
    restarted = subprocess.run(
        [sys.executable, "-c", worker, str(lab.engine.url), os.environ["STUDYAGENT_TEST_REDIS_URL"],
         lab.store.prefix, lab.settings.chat_teach_back_redis_run_id, str(attempt_id)],
        capture_output=True, text=True, timeout=16,
    )
    assert restarted.returncode == 0, restarted.stderr
    assert frames(lab.client.get("/api/chat/stream/resume-settlement"))[-1][0] == "done"
    with lab.sessions() as db:
        assert db.get(TeachBackTurn, attempt_id).phase == "finished"
    assert lab.count(LLMUsageEvent) == 1 and lab.requests == 1


def test_a02_a03_a08_ban_role_context_and_imported_dialogue(lab, monkeypatch):
    from datetime import UTC, datetime, timedelta

    with lab.sessions.begin() as db:
        db.get(User, lab.owner).chat_banned_until = datetime.now(UTC) + timedelta(days=1)
    assert lab.start().status_code == 403
    assert lab.history().status_code == 200
    with lab.sessions.begin() as db:
        db.get(User, lab.owner).chat_banned_until = None
        db.get(Message, lab.anchor).agent_role_snapshot = {"applied": True}
    assert lab.start().status_code == 403
    with lab.sessions.begin() as db:
        db.get(Message, lab.anchor).agent_role_snapshot = None
        db.get(Conversation, lab.cid).subject = "数学"
    assert lab.start().status_code == 403
    with lab.sessions.begin() as db:
        db.get(Conversation, lab.cid).subject = "物理"
    with monkeypatch.context() as patch:
        patch.setattr(teach_back_service.integration_service, "context_row", lambda *_args, **_kwargs: {"source_app": "hsp"})
        assert lab.start().status_code == 403
    assert lab.start(target="diagram").status_code == 422
    assert not lab.posts


def test_a14_two_python_processes_claim_same_sqlite_attempt(lab):
    import subprocess
    import sys

    state = lab.start().json()
    body = lab.body(state, "two-process")
    code = """
import json
import sys
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from backend.config import Settings
from backend.models.user import User
from backend.models.schemas import TeachBackSend
from backend.services import teach_back_service as study
from backend.services.store_service import RedisStore
url, address, prefix, run_id, owner, cid, body = sys.argv[1:]
sessions = sessionmaker(bind=create_engine(url, connect_args={'timeout': 12}), expire_on_commit=False)
study.SessionLocal = sessions
study.store = RedisStore(address, prefix)
settings = Settings(CHAT_TEACH_BACK_ENABLED=True, CHAT_TEACH_BACK_STUDENT_IDS=owner,
                    CHAT_TEACH_BACK_MODEL_KEYS='fixture-text', CHAT_TEACH_BACK_CLASSIFIER_KEY='fixture-classifier',
                    CHAT_TEACH_BACK_REDIS_RUN_ID=run_id)
study.get_settings = lambda: settings
with sessions() as db:
    admitted = study.admit(db, db.get(User, int(owner)), int(cid), TeachBackSend.model_validate_json(body))
    print(json.dumps([admitted.attempt_id, admitted.is_new]))
study.store.client.close()
"""
    args = [sys.executable, "-c", code, str(lab.engine.url), os.environ["STUDYAGENT_TEST_REDIS_URL"],
            lab.store.prefix, lab.settings.chat_teach_back_redis_run_id, str(lab.owner), str(lab.cid), json.dumps(body)]
    children = [subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    try:
        replies = []
        for child in children:
            stdout, stderr = child.communicate(timeout=18)
            assert child.returncode == 0, stderr
            replies.append(json.loads(stdout.splitlines()[-1]))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    assert replies[0][0] == replies[1][0]
    assert sorted(result[1] for result in replies) == [False, True]
    assert lab.count(TeachBackTurn) == 1 and lab.requests == 0


def test_real_local_http_sse_uses_only_meta_and_validated_done(lab):
    import socket
    from threading import Thread
    from time import monotonic, sleep

    import uvicorn

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(lab.client.app, lifespan="off", ws="none", log_config=None, access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            until = monotonic() + 6
            while not server.started and monotonic() < until:
                sleep(0.01)
            assert server.started
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=8, trust_env=False) as http:
                opened = http.post(lab.route(), json={
                    "action": "start", "expected_version": 0, "anchor_message_id": lab.anchor, "target": "relation",
                })
                assert opened.is_success, opened.text
                outcome = http.post(f"/api/chat/stream/teach-back/{lab.cid}", json=lab.body(opened.json(), "local-sse"))
                assert outcome.headers["content-type"].startswith("text/event-stream")
                assert outcome.headers["x-accel-buffering"] == "no"
                assert [event for event, _ in frames(outcome)] == ["meta", "done"]
                assert frames(outcome)[-1][1]["content"] == teach_back_policy.PROBES["referent"]
        finally:
            server.should_exit = True
            thread.join(8)
        assert not thread.is_alive()


def test_a08_only_owned_existing_image_supplies_a_diagram_target(lab, tmp_path, monkeypatch):
    from backend.models import ChatMessageAttachment

    monkeypatch.setattr(teach_back_service.chat_attachment_service, "base_dir", tmp_path)
    sketch = tmp_path / "synthetic.png"
    sketch.write_bytes(b"fixture path check only")
    with lab.sessions.begin() as db:
        message = db.scalar(select(Message).where(Message.conversation_id == lab.cid, Message.role == MessageRole.USER))
        db.add(ChatMessageAttachment(
            message_id=message.id, owner_student_id=lab.other, storage_key=sketch.name,
            original_filename=sketch.name, mime_type="image/png", file_size=sketch.stat().st_size,
            sha256="1" * 64, ocr_status="paddleocr",
            understanding_json=json.dumps({"_chat_context": {"task_status": "ready"},
                                           "diagrams": ["一张合成示意图"]}, ensure_ascii=False),
        ))
    assert lab.history().status_code == 200 and not lab.history().json()["teach_back"]["available"]
    assert lab.start(target="diagram").status_code == 404
    with lab.sessions.begin() as db:
        db.scalar(select(ChatMessageAttachment)).owner_student_id = lab.owner
    state = lab.start(target="diagram").json()
    assert "diagram" in state["allowed_targets"]
    sketch.unlink()
    assert lab.send(lab.body(state, "lost-diagram")).json()["detail"]["code"] == "teach_back_stale"
    assert not lab.posts


def test_a12_frozen_visible_default_and_unsupported_billing_do_not_make_a_post(lab):
    from backend.models import LLMQuotaPolicy, QuotaBillingMode

    state = lab.start().json()
    with lab.sessions.begin() as db:
        classifier = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == "fixture-classifier"))
        classifier.sort_order = 1
    rejected = lab.send(lab.body(state, "default-changed", explicit_model=False))
    assert rejected.json()["detail"]["code"] == "selected_model_unavailable"
    for billing in (QuotaBillingMode.TOKEN_USAGE, QuotaBillingMode.FREE_LOCAL):
        with lab.sessions.begin() as db:
            model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == "fixture-text"))
            db.scalar(select(LLMQuotaPolicy).where(LLMQuotaPolicy.model_config_id == model.id)).billing_mode = billing
        assert lab.send(lab.body(state, f"unsupported-{billing.value}")).json()["detail"]["code"] == "selected_model_unavailable"
    lab.settings.chat_teach_back_free_local_model_keys = "fixture-text"
    assert lab.send(lab.body(state, "free-remote")).json()["detail"]["code"] == "selected_model_unavailable"
    assert lab.count(TeachBackTurn) == 0 and not lab.posts


def test_a07_same_student_words_follow_context_and_correction():
    contexts = [
        teach_back_policy.ListeningContext("两种方法均可分析。", "讨论这个关系。", "符号中的量指什么？", None),
        teach_back_policy.ListeningContext("两种方法均可分析。", "讨论这个关系。", "这个关系在怎样的条件下适用？", None),
    ]
    text = "我原先讲的是别的量。我改口讲这个量和条件。"
    for context, gap in zip(contexts, ("referent", "condition")):
        prepared, fragments = teach_back_policy.prompt(context, "relation", [], text)
        assert json.loads(prepared[-1]["content"])["导师上一问"] == context.anchor
        answer = teach_back_policy.decide(
            json.dumps({"action": "probe", "gap": gap, "evidence": [2], "support": "none"}),
            context=context, target="relation", history=[], fragments=fragments, previous_gaps=set(), limit=2,
        )
        assert answer.gap == gap
        assert teach_back_policy.decide(
            json.dumps({"action": "probe", "gap": gap, "evidence": [2], "support": "none"}),
            context=context, target="relation", history=[], fragments=fragments, previous_gaps={gap}, limit=2,
        ).action == "pause"


def test_a17_stop_local_dispatch_and_unknown_worker_are_distinguished(lab):
    state = lab.start().json()
    lab.gate, lab.entered = Event(), Event()
    with ThreadPoolExecutor() as pool:
        future = pool.submit(lab.send, lab.body(state, "stop-live"))
        assert lab.entered.wait(5)
        stopped = lab.client.delete("/api/chat/requests/stop-live")
        lab.gate.set()
        assert stopped.json()["stopped"] is True and stopped.json()["pending"] is True
        assert future.result(7).status_code == 200
    assert lab.count(LLMUsageEvent) == 0
    lab.client.portal.call(lab.jobs.jobs.clear)
    unknown = lab.client.delete("/api/chat/requests/stop-live")
    assert unknown.json()["stopped"] is False and unknown.json()["pending"] is True
    assert frames(lab.client.get("/api/chat/stream/stop-live"))[-1][1]["code"] == "quota_settlement_unconfirmed"
    latest = lab.history().json()["teach_back"]
    exited = lab.client.post(lab.route(), json={
        "action": "exit", "episode_id": latest["episode_id"], "expected_version": latest["version"],
    }).json()
    assert exited["mode"] == "ordinary" and exited["pending_status"] == "unsettled"
    assert lab.start(exited["version"]).status_code == 429
    with lab.sessions() as db:
        teach_back_service.guard_ordinary(db, lab.cid)


@pytest.mark.parametrize(("limited", "limit"), [
    ("user_daily_request_limit", None),
    ("user_daily_request_limit", 0),
    ("school_daily_request_limit", 0),
    ("provider_rolling_5h_request_limit", -1),
    ("provider_weekly_request_limit", 2**53),
])
def test_request_count_requires_valid_student_and_optional_limits(lab, limited, limit):
    with lab.sessions.begin() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == "fixture-text"))
        setattr(model.quota_policy, limited, limit)
    assert lab.history().json()["teach_back"]["available"] is False
    assert lab.start().status_code == 403
    assert lab.posts == []


@pytest.mark.parametrize("limited", [
    "user_daily_request_limit", "school_daily_request_limit",
    "provider_rolling_5h_request_limit", "provider_weekly_request_limit",
])
def test_request_count_keeps_each_configured_limit(lab, limited):
    with lab.sessions.begin() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == "fixture-text"))
        policy = model.quota_policy
        for field in ("school_daily_request_limit", "provider_rolling_5h_request_limit", "provider_weekly_request_limit"):
            setattr(policy, field, None)
        setattr(policy, limited, 1)
        if limited != "user_daily_request_limit":
            quota = LLMQuotaService(store=lab.store)
            user = db.get(User, lab.owner)
            keys, _, _ = quota._reservation_keys_and_amount(user, model, policy, [])
            lab.store.client.set(lab.store._key(keys[-1].key), 1)
    state = lab.start().json()
    if limited == "user_daily_request_limit":
        first = frames(lab.send(lab.body(state, "only-request")))[-1]
        assert first[0] == "done"
        state = first[1]
    result = frames(lab.send(lab.body(state, "over-limit")))[-1]
    assert result[0] == "error" and result[1]["code"] == "llm_quota_exhausted"
    assert lab.requests == int(limited == "user_daily_request_limit")
    assert lab.count(LLMUsageEvent) == lab.requests


def test_request_count_null_windows_still_needs_shared_store_and_keeps_real_usage(lab, monkeypatch):
    from redis.exceptions import ConnectionError

    with lab.sessions.begin() as db:
        for model in db.scalars(select(LLMModelConfig)):
            policy = model.quota_policy
            policy.school_daily_request_limit = None
            policy.provider_rolling_5h_request_limit = policy.provider_weekly_request_limit = None

    def broken(*args, **kwargs):
        raise ConnectionError("isolated failure")

    with monkeypatch.context() as patch:
        patch.setattr(lab.store.client, "evalsha", broken)
        assert lab.history().json()["teach_back"]["available"] is False
        assert lab.start().status_code == 503
        assert lab.posts == []

    start = lab.start().json()
    terminal = frames(lab.send(lab.body(start, "student-only")))[-1]
    assert terminal[0] == "done"
    lab.client.portal.call(lab.jobs.jobs.clear)
    assert frames(lab.client.get("/api/chat/stream/student-only"))[-1] == terminal
    assert lab.requests == 1
    assert lab.posts.count(("fixture-classifier.invalid", False)) == 2
    with lab.sessions() as db:
        event = db.scalar(select(LLMUsageEvent))
        assert event.request_count == 1 and event.total_tokens == 15
        snapshot = event.policy_snapshot_json
        assert all(snapshot[field] is None for field in (
            "school_daily_request_limit", "provider_rolling_5h_request_limit", "provider_weekly_request_limit",
        ))
    assert not list(lab.store.client.scan_iter(match=lab.store._key("quota:req:provider:*")))
    assert not list(lab.store.client.scan_iter(match=lab.store._key("quota:req:school:*")))


def test_invalid_classifier_policy_after_admission_does_not_dispatch_output_classification(lab):
    state = lab.start().json()
    lab.gate, lab.entered = Event(), Event()
    with ThreadPoolExecutor() as pool:
        in_flight = pool.submit(lab.send, lab.body(state, "classifier-policy-revoked"))
        assert lab.entered.wait(5)
        with lab.sessions.begin() as db:
            classifier = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == "fixture-classifier"))
            classifier.quota_policy = None
        lab.gate.set()
        result = frames(in_flight.result(7))[-1]
    assert result[0] == "error"
    assert lab.posts.count(("fixture-classifier.invalid", False)) == 1
    assert lab.requests == 1
    with lab.sessions() as db:
        event = db.scalar(select(LLMUsageEvent))
        assert event.request_count == 0 and event.total_tokens == 15
    assert lab.history().json()["teach_back"]["available"] is False


def test_stale_redis_run_id_with_matching_marker_is_not_a_valid_epoch(lab):
    stale = "0" * 40
    lab.settings.chat_teach_back_redis_run_id = stale
    lab.store.set(TEACH_BACK_QUOTA_EPOCH_KEY, stale)
    assert lab.history().json()["teach_back"]["available"] is False
    assert lab.start().status_code == 503
    assert lab.store.get(TEACH_BACK_QUOTA_EPOCH_KEY) == stale
    assert lab.posts == []


@pytest.mark.parametrize(("client_get", "expected_dispatches"), [(1, 0), (3, 2)])
def test_continuity_checked_after_waiting_for_classifier_http_client(lab, monkeypatch, client_get, expected_dispatches):
    previous_get = llm_service._get_chat_http_client
    acquisitions = 0

    async def get_client():
        nonlocal acquisitions
        client = await previous_get()
        acquisitions += 1
        if acquisitions == client_get:
            lab.store.delete(TEACH_BACK_QUOTA_EPOCH_KEY)
        return client

    monkeypatch.setattr(llm_service, "_get_chat_http_client", get_client)
    started = lab.start().json()
    response = frames(lab.send(lab.body(started, "before-classification")))[-1]
    assert response[0] == "error"
    assert len(lab.posts) == expected_dispatches
    assert lab.count(LLMUsageEvent) == 0
    assert lab.store.get(TEACH_BACK_QUOTA_EPOCH_KEY) is None
    turns = lab.history().json()["teach_back"]["turns"]
    assert all(not turn["content"] and not turn["explained"] for turn in turns)
    with lab.sessions() as db:
        turn = db.scalar(select(TeachBackTurn))
        if client_get == 3:
            assert turn.settlement_json["total_tokens"] == 15
            assert turn.settlement_json["charge_quota"] is False
            assert turn.phase == "settling"
        else:
            assert turn.settlement_json is None and turn.phase == "finished"


def test_continuity_loss_during_output_classification_preserves_usage_without_publishing(lab, monkeypatch):
    cls = ("fixture-classifier.invalid", False)

    async def transport(request):
        result = await lab.transport(request)
        if lab.posts.count(cls) == 2:
            lab.store.delete(TEACH_BACK_QUOTA_EPOCH_KEY)
        return result

    replacement = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    monkeypatch.setattr(llm_service, "_chat_http_client", replacement)
    state = lab.start().json()
    try:
        body = lab.body(state, "output-in-flight")
        original = frames(lab.send(body))[-1]
        assert original[0] == "error" and original[1]["code"] == "quota_settlement_unconfirmed"
        assert lab.posts == [cls, ("fixture-text.invalid", True), cls]
        assert lab.count(LLMUsageEvent) == 0

        lab.client.portal.call(lab.jobs.jobs.clear)
        assert frames(lab.client.get("/api/chat/stream/output-in-flight"))[-1] == original
        assert lab.count(LLMUsageEvent) == 0
        with lab.sessions() as db:
            turn = db.scalar(select(TeachBackTurn))
            assert turn.phase == "settling"
            assert turn.settlement_json["total_tokens"] == 15
            assert turn.settlement_json["charge_quota"] is False

        lab.store.set(TEACH_BACK_QUOTA_EPOCH_KEY, lab.settings.chat_teach_back_redis_run_id)
        replay = frames(lab.client.get("/api/chat/stream/output-in-flight"))[-1]
        assert replay[0] == "error" and len(lab.posts) == 3
        assert frames(lab.send(body))[-1] == replay
        with lab.sessions() as db:
            events = db.scalars(select(LLMUsageEvent)).all()
            assert [(event.request_count, event.total_tokens) for event in events] == [(0, 15)]
    finally:
        lab.client.portal.call(replacement.aclose)


def test_completed_replay_and_exit_survive_continuity_loss(lab):
    state = lab.start().json()
    body = lab.body(state, "before-epoch-loss")
    done = frames(lab.send(body))[-1]
    assert done[0] == "done"
    lab.store.delete(TEACH_BACK_QUOTA_EPOCH_KEY)
    latest = lab.history().json()["teach_back"]
    assert latest["available"] is False
    assert frames(lab.client.get("/api/chat/stream/before-epoch-loss"))[-1] == done
    assert frames(lab.send(body))[-1] == done
    result = lab.client.post(lab.route(), json={
        "action": "exit", "episode_id": latest["episode_id"], "expected_version": latest["version"],
    })
    assert result.status_code == 200 and result.json()["mode"] == "ordinary"
    assert lab.count(Message) == 2 and lab.requests == 1


def test_teach_back_does_not_dispatch_medical_consultations(lab):
    start = lab.start().json()
    response = lab.send(lab.body(start, message="我头疼，布洛芬一次吃几片？"))
    assert response.status_code == 422
    assert "医学咨询" in response.json()["detail"]["message"]
    assert lab.count(LLMUsageEvent) == 0 and not lab.posts
