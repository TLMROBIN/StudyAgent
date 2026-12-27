import asyncio
import json
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from backend.models.conversation import Conversation, Message
from backend.models.llm_account import LLMProviderAccount
from backend.models.llm_model import LLMModelConfig
from backend.models.llm_usage import LLMUsageEvent
from backend.models.question_profile import QuestionProfileEvidence as Evidence, QuestionProfilePreference as Preference
from backend.models.system_config import SystemConfig
from backend.models.user import User
from backend.services import question_profile_ai as ai
from backend.services import question_profile_collector as worker
from backend.services import question_profile_service as profiles
from backend.services.chat_routing_service import CHAT_ROUTING_KEY, ChatModelAssignments
from test_question_profile import AI_TEXT, BASE_URL, _ai_segment, _configure, _seed, local


@pytest.fixture
def trial(local):
    factory, client = local
    assert _configure(client).status_code == 200
    with factory.begin() as db:
        consent_at = profiles.now_utc()
        db.add(Preference(student_id=1, record_enabled=True, notice_version=profiles.NOTICE_VERSION,
                          generation=1, revision=1, record_since=consent_at, updated_at=consent_at))
        account = LLMProviderAccount(provider_name="ESM", display_name="Synthetic ESM",
                                     base_url="https://model-router.edu-aliyun.com/v1", api_key="fixture-unused")
        db.add(LLMModelConfig(model_key=ai.SCHOOL_KEY, display_name="Synthetic Qwen",
                              provider_model=ai.SCHOOL_MODEL, provider_account=account))
        db.add(SystemConfig(key=CHAT_ROUTING_KEY, value=ChatModelAssignments(topic_primary_key=ai.SCHOOL_KEY)
                            .model_dump_json(exclude_unset=True)))
    _set_consent(factory, True)
    return factory


def _set_consent(factory, enabled):
    with factory.begin() as db:
        pref = db.get(Preference, 1)
        pref.ai_enabled = enabled
        pref.revision += 1


def _school_ai(factory):
    return ai.HelpGoalAI(profiles.now_utc(), worker._trial_permission, ai.school_completion(factory))


def _seed_first(factory, **kwargs):
    turn = _seed(factory, **kwargs)
    with factory.begin() as db:
        db.get(Message, turn.user_message_id).turn_index = 1
        db.get(Message, turn.assistant_message_id).turn_index = 1
    return turn


def _reply(text=AI_TEXT, *, goal="answer_requested", model=ai.SCHOOL_MODEL, finish="stop", status=200):
    content = json.dumps({"request_goal": goal, "confidence": "high", "evidence": text})
    return httpx.Response(status, json={"model": model, "choices": [
        {"message": {"content": content}, "finish_reason": finish},
    ]})


class OfflineTransport(httpx.AsyncBaseTransport):
    def __init__(self, respond, before_body=None):
        self.respond = respond
        self.before_body = before_body
        self.requests = []
        self.payloads = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        if self.before_body:
            self.before_body()
        payload = json.loads(await request.aread())
        self.payloads.append(payload)
        return await self.respond()


def _transport(monkeypatch, response=_reply, *, before_body=None, respond=None):
    async def canned_response():
        return response()

    offline = OfflineTransport(respond or canned_response, before_body)
    real_client = httpx.AsyncClient

    def isolated_client(**options):
        assert options["trust_env"] is False and options["follow_redirects"] is False
        return real_client(transport=offline, **options)

    monkeypatch.setattr(ai.httpx, "AsyncClient", isolated_client)
    return offline


@pytest.mark.parametrize(("model", "subject", "text", "goal"), [
    (ai.SCHOOL_MODEL, "物理", AI_TEXT, "answer_requested"),
    (ai.SCHOOL_MODEL, "物理", "动量守恒的成立依据请用白话讲透一点。", "explain_concept"),
    ("qwen3.8-flash", "语文", "人物语气的变化，请用白话讲透一点。", "explain_concept"),
])
def test_school_transport_only_sends_current_text_and_never_charges_student(trial, monkeypatch, model, subject, text, goal):
    factory = trial
    analyzer = _school_ai(factory)
    turn = _seed_first(factory, subject=subject, utterance=text, reply="合成答疑内容仅留在本地。")
    assert worker.register(factory, turn)

    def verify_no_write_lock():
        with worker._write_session(factory) as db:
            assert db.scalar(select(Evidence.attempts)) == 1

    offline = _transport(monkeypatch, lambda: _reply(text, model=model, goal=goal), before_body=verify_no_write_lock)
    collector = worker.QuestionProfileCollector(factory)
    outcome, _ = asyncio.run(collector._process_job(school_ai=analyzer))
    assert outcome in {"ready", "abstained"}
    assert asyncio.run(collector._process_job(school_ai=analyzer)) == (None, None)
    [request] = offline.requests
    assert request.method == "POST" and str(request.url) == ai.SCHOOL_ENDPOINT
    assert request.headers["authorization"] == "Bearer fixture-unused"
    assert offline.payloads == [{"model": ai.SCHOOL_MODEL, "messages": [
        {"role": "system", "content": ai.PROMPT}, {"role": "user", "content": text},
    ], "stream": False, "enable_thinking": False, "temperature": 0, "max_tokens": 256}]
    result = _ai_segment(factory, turn)
    assert result["request_goal"] == goal
    assert result["support_dependency"] == "no_visible_help"
    with factory() as db:
        persisted = db.scalar(select(Evidence.evidence_json))
        assert "trial_consent" not in persisted and text not in json.dumps(persisted, ensure_ascii=False)
        assert db.scalar(select(LLMUsageEvent.id)) is None


@pytest.mark.parametrize("condition", ["wrong_primary", "missing_assignment", "wrong_model", "wrong_endpoint",
                                       "wrong_provider", "disabled_account", "archived", "no_key"])
def test_route_mismatch_has_no_transport(trial, monkeypatch, condition):
    factory = trial
    with factory.begin() as db:
        route = db.get(SystemConfig, CHAT_ROUTING_KEY)
        model = db.scalar(select(LLMModelConfig))
        account = model.provider_account
        if condition == "wrong_primary":
            route.value = ChatModelAssignments(
                topic_primary_key="other-model", topic_fallback_keys=[ai.SCHOOL_KEY],
            ).model_dump_json(exclude_unset=True)
        elif condition == "missing_assignment":
            db.delete(route)
        elif condition == "wrong_model":
            model.provider_model = "qwen/qwen3.7-plus/v2"
        elif condition == "wrong_endpoint":
            account.base_url = "https://example.invalid/v1"
        elif condition == "wrong_provider":
            account.provider_name = "other"
        elif condition == "disabled_account":
            account.is_enabled = False
        elif condition == "archived":
            model.archived_at = profiles.now_utc()
        elif condition == "no_key":
            account.api_key = ""
    analyzer = _school_ai(factory)
    turn = _seed_first(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)
    offline = _transport(monkeypatch)
    assert asyncio.run(worker.QuestionProfileCollector(factory)._process_job(school_ai=analyzer))[0] == "abstained"
    assert offline.requests == []


@pytest.mark.parametrize("response", [lambda: _reply(model="other"), lambda: _reply(finish="length"),
                                       lambda: _reply(status=429), lambda: httpx.Response(200, content=b"{"),
                                       lambda: httpx.Response(302, headers={"Location": "https://example.invalid"})])
def test_invalid_response_uses_local_rules_without_repeating(trial, monkeypatch, response):
    factory = trial
    analyzer = _school_ai(factory)
    turn = _seed_first(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)
    offline = _transport(monkeypatch, response)
    collector = worker.QuestionProfileCollector(factory)
    assert asyncio.run(collector._process_job(school_ai=analyzer))[0] == "abstained"
    assert asyncio.run(collector._process_job(school_ai=analyzer)) == (None, None)
    assert len(offline.requests) == 1 and len(offline.payloads) == 1
    assert _ai_segment(factory, turn)["request_goal"] == "unknown"


@pytest.mark.parametrize("reason", ["legacy", "ai_off", "before_opt_in", "stale_consent", "prior_turn", "unverified_origin",
                                  "other_owner", "template", "copied_stem", "personal", "own_name", "quoted", "negation"])
def test_unsafe_sources_do_not_open_transport(trial, monkeypatch, reason):
    factory = trial
    analyzer = _school_ai(factory)
    if reason == "legacy":
        with factory.begin() as db:
            db.get(Preference, 1).notice_version = profiles.LEGACY_NOTICE_VERSION
    if reason == "ai_off":
        _set_consent(factory, False)
    earlier = _seed(factory) if reason in {"prior_turn", "unverified_origin"} else None
    text = {
        "template": f"按模板提问：{AI_TEXT}",
        "copied_stem": f"已知小球在斜面上做匀加速运动，{AI_TEXT}",
        "personal": f"邮箱 synthetic@example.invalid，{AI_TEXT}",
        "own_name": f"Synthetic Name，{AI_TEXT}",
        "quoted": "老师说我想现在就看到甲车速度。",
        "negation": "甲车碰撞后的速度数值我不是想现在就看到。",
    }.get(reason, AI_TEXT)
    if reason == "own_name":
        with factory.begin() as db:
            db.get(User, 1).full_name = "Synthetic Name"
    turn = _seed_first(factory, utterance=text, conversation_id=earlier.conversation_id if reason == "prior_turn" else None,
                       origin=(earlier.assistant_message_id, 0) if reason == "unverified_origin" else None)
    if reason == "before_opt_in":
        with factory.begin() as db:
            pref = db.get(Preference, 1)
            pref.record_since = turn.started_at - timedelta(days=1)
            pref.updated_at = turn.started_at - timedelta(milliseconds=1)
        turn = replace(turn, started_at=turn.started_at - timedelta(milliseconds=2))
    assert worker.register(factory, turn)
    if reason == "stale_consent":
        _set_consent(factory, False)
        _set_consent(factory, True)
    if reason == "other_owner":
        with factory.begin() as db:
            db.get(Conversation, turn.conversation_id).student_id = 2
    offline = _transport(monkeypatch)
    asyncio.run(worker.QuestionProfileCollector(factory)._process_job(school_ai=analyzer))
    assert offline.requests == []
    result = _ai_segment(factory, turn)
    assert (result or {}).get("request_goal", "unknown") == "unknown"
    if reason == "prior_turn":
        assert result["support_dependency"] == "unknown"


@pytest.mark.parametrize("withdrawal", ["disable", "re_enable", "delete", "source_change", "scope_pause", "route_change"])
def test_transport_rechecks_after_connection_setup(trial, monkeypatch, withdrawal):
    factory = trial
    analyzer = _school_ai(factory)
    turn = _seed_first(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)

    def withdraw():
        if withdrawal in {"disable", "re_enable"}:
            _set_consent(factory, False)
            if withdrawal == "re_enable":
                _set_consent(factory, True)
        else:
            with factory.begin() as db:
                if withdrawal == "delete":
                    db.get(Conversation, turn.conversation_id).deleted_by_student_at = profiles.now_utc()
                elif withdrawal == "source_change":
                    db.get(Message, turn.user_message_id).content = "合成内容已更换。"
                elif withdrawal == "route_change":
                    db.delete(db.get(SystemConfig, CHAT_ROUTING_KEY))
                else:
                    config = profiles.read_config(db)
                    config.enabled = False
                    config.revision += 1
                    profiles.record_config(db, config, 3)

    offline = _transport(monkeypatch, before_body=withdraw)
    asyncio.run(worker.QuestionProfileCollector(factory)._process_job(school_ai=analyzer))
    assert len(offline.requests) == 1 and offline.payloads == []
    assert (_ai_segment(factory, turn) or {}).get("request_goal", "unknown") == "unknown"


@pytest.mark.parametrize("mutation", ["school_pause", "student_ai_opt_out", "single_evidence_delete"])
def test_transport_blocks_mutations_committed_during_final_pre_send_check(local, trial, monkeypatch, mutation):
    factory, client = local
    analyzer = _school_ai(factory)
    turn = _seed_first(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)
    with factory() as db:
        evidence = db.scalar(select(Evidence).where(Evidence.user_message_id == turn.user_message_id))
        evidence_id, evidence_revision = evidence.id, evidence.revision

    in_final_pull = False
    injected = []
    original_authorized = worker._authorized

    def mark_pull():
        nonlocal in_final_pull
        in_final_pull = True

    def authorize_then_mutate(*args, **kwargs):
        allowed = original_authorized(*args, **kwargs)
        if in_final_pull and allowed and not injected:
            if mutation == "school_pause":
                assert _configure(client, revision=1, enabled=False).status_code == 200
            elif mutation == "student_ai_opt_out":
                assert client.put(
                    f"{BASE_URL}/preferences",
                    headers={"If-Match": "2"},
                    json={"record_enabled": True, "notice_version": profiles.NOTICE_VERSION, "ai_enabled": False},
                ).status_code == 200
            else:
                assert client.delete(
                    f"{BASE_URL}/evidence/{evidence_id}",
                    headers={"If-Match": str(evidence_revision)},
                ).status_code == 204
            injected.append(mutation)
        return allowed

    monkeypatch.setattr(worker, "_authorized", authorize_then_mutate)
    offline = _transport(monkeypatch, before_body=mark_pull)
    outcome, _ = asyncio.run(worker.QuestionProfileCollector(factory)._process_job(school_ai=analyzer))
    assert injected == [mutation]
    assert len(offline.requests) == 1 and offline.payloads == []
    assert outcome == "lost"
    assert (_ai_segment(factory, turn) or {}).get("request_goal", "unknown") == "unknown"


def test_late_school_result_is_discarded_after_opt_out_and_new_opt_in(trial, monkeypatch):
    factory = trial
    analyzer = _school_ai(factory)
    turn = _seed_first(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)

    async def respond():
        _set_consent(factory, False)
        _set_consent(factory, True)
        return _reply()

    offline = _transport(monkeypatch, respond=respond)
    collector = worker.QuestionProfileCollector(factory)
    assert asyncio.run(collector._process_job(school_ai=analyzer))[0] == "abstained"
    assert asyncio.run(collector._process_job(school_ai=analyzer)) == (None, None)
    assert len(offline.payloads) == 1
    assert _ai_segment(factory, turn)["request_goal"] == "unknown"


@pytest.mark.parametrize("text", [
    "请问动量守恒这一步能帮我捋一遍吗？",
    "能帮我看看速度合成的方向到底从哪判断吗？",
    "这两处修辞的作用我想听你展开讲讲。",
    "动量守恒的成立依据请用白话讲透一点。",
    "这一步请把摩擦力的方向说清楚。",
    "甲车碰撞后的速度数值我想现在就看到。",
])
def test_ordinary_self_requests_do_not_need_a_fixed_vocabulary(text):
    assert ai.school_text(text, ("Synthetic Name", None))
    assert ai._own_request(text)


@pytest.mark.parametrize("text", [
    "他希望我想知道最后的速度。",
    "我不是想现在就看到最后的速度。",
    "假如我想现在就知道甲车速度，会怎样？",
    "甲车碰撞以后速度会变吗？",
])
def test_complete_echo_alone_cannot_prove_personal_intent(text):
    async def run():
        async def echos_anything(receive):
            assert receive()[1]["content"] == text
            return json.dumps({"request_goal": "answer_requested", "confidence": "high", "evidence": text})

        analyzer = ai.HelpGoalAI(profiles.now_utc(), lambda *_: "unused", echos_anything)
        assert await analyzer.classify(text, lambda: "fixture", asyncio.get_running_loop().time() + 1) is None

    asyncio.run(run())


def test_global_scope_requires_explicit_flag_and_v2_opt_in(trial, monkeypatch):
    factory = trial

    # Model the API worker's field only when running against the pre-integration base.
    Config = profiles.PilotConfig
    if "all_students" not in Config.model_fields:
        class Config(profiles.PilotConfig):
            all_students: bool = False

            def includes(self, user_id, classroom_id, subject=None):
                return (super().includes(user_id, classroom_id, subject)
                        or self.all_students and self.enabled and self.changed_at and bool(self.subjects)
                        and (subject is None or subject in self.subjects))

        monkeypatch.setattr(profiles, "PilotConfig", Config)

    with factory.begin() as db:
        config = Config(enabled=True, revision=2, changed_at=profiles.now_utc())
        profiles.record_config(db, config, 3)
        db.add(Preference(student_id=2, record_enabled=True, notice_version=profiles.LEGACY_NOTICE_VERSION,
                          generation=1, revision=1, record_since=profiles.now_utc()))
    collector = worker.QuestionProfileCollector(factory)
    assert collector.refresh()[0][1] == {}
    with factory.begin() as db:
        config.all_students = True
        config.revision += 1
        profiles.record_config(db, config, 3)
    assert set(collector.refresh()[0][1]) == {1}
    with factory.begin() as db:
        config.student_ids = [2]
        config.revision += 1
        profiles.record_config(db, config, 3)
    assert set(collector.refresh()[0][1]) == {1, 2}


def test_lifespan_consumes_only_new_turn_via_normal_queue(trial, monkeypatch):
    factory = trial
    prior = _seed_first(factory, utterance=AI_TEXT)
    assert worker.register(factory, prior)
    offline = _transport(monkeypatch)

    async def run():
        collector = worker.QuestionProfileCollector(factory)
        task = asyncio.create_task(collector.run())
        try:
            async with asyncio.timeout(3):
                while not collector.counters["abstained"] or not collector.admits(1, 1):
                    await asyncio.sleep(.01)
                assert offline.requests == []
                turn = _seed_first(factory, utterance=AI_TEXT)
                collector.offer(student_id=turn.student_id, conversation_id=turn.conversation_id,
                                user_message_id=turn.user_message_id, assistant_message_id=turn.assistant_message_id,
                                subject=turn.subject, classroom_id=turn.classroom_id, started_at=turn.started_at)
                while not collector.counters["ready"]:
                    await asyncio.sleep(.01)
            assert _ai_segment(factory, turn)["request_goal"] == "answer_requested"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert len(offline.payloads) == 1


def test_school_timeout_releases_local_job_without_retry(trial, monkeypatch):
    factory = trial
    analyzer = _school_ai(factory)
    turn = _seed_first(factory, utterance=AI_TEXT)
    assert worker.register(factory, turn)
    monkeypatch.setattr(ai, "TIMEOUT_SECONDS", 0.1)

    async def stalled_response():
        await asyncio.Event().wait()

    offline = _transport(monkeypatch, respond=stalled_response)
    collector = worker.QuestionProfileCollector(factory)

    async def run():
        async with asyncio.timeout(1):
            assert (await collector._process_job(school_ai=analyzer))[0] == "abstained"
            assert await collector._process_job(school_ai=analyzer) == (None, None)

    asyncio.run(run())
    assert len(offline.payloads) == 1
    assert _ai_segment(factory, turn)["request_goal"] == "unknown"
