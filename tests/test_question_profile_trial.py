import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text

from backend import config as settings
from backend.database import Base
from backend.models.conversation import Conversation, Message
from backend.models.question_profile import QuestionProfileFeedback as Feedback
from backend.models.user import User
from backend.services import question_profile_ai as help_ai
from test_question_profile import (
    BASE_URL, Evidence, Preference, _configure, _record_at_source, _seed, local, profiles, worker,
)

ADMIN = "/api/question-profile/admin"
V2 = "question-profile-trial-v2"
LEGACY = "question-profile-p1"
PHYSICS = {"subject": "物理"}


def _preferences(client, revision=0, *, ai=False, notice=V2, enabled=True, actor=1):
    return client.put(f"{BASE_URL}/preferences", headers={"If-Match": str(revision), "x-actor": str(actor)},
                      json={"record_enabled": enabled, "notice_version": notice, "ai_enabled": ai})


def _summary(client, *, actor=1, subject="物理"):
    return client.get(BASE_URL, params={"subject": subject}, headers={"x-actor": str(actor)}).json()


def _administrator(client, *, actor=3, student=1, subject="物理"):
    return client.get(f"{ADMIN}/students/{student}", params={"subject": subject}, headers={"x-actor": str(actor)})


def _rate(client, observation_id, rating, *, actor=1, subject="物理", revision=0):
    return client.put(f"{BASE_URL}/feedback", headers={"x-actor": str(actor), "If-Match": str(revision)},
                      json={"subject": subject, "observation_id": observation_id, "rating": rating})


def _open(local, *, ai=False):
    factory, client = local
    assert _configure(client).status_code == 200
    assert _preferences(client, ai=ai).status_code == 200
    with factory.begin() as db:
        config = profiles.read_config(db)
        config.changed_at = profiles.now_utc() - timedelta(days=40)
        profiles.record_config(db, config, 3)
        db.get(Preference, 1).record_since = config.changed_at


def _questions(factory, clock, *, stems=True, utterance="速度方向为什么发生变化？"):
    return [
        _record_at_source(factory, _seed(factory, stem=str(i) if stems else None,
                                         offset=i, utterance=utterance), clock)
        for i in range(1, 4)
    ]


def test_explicit_school_scope_never_expands_legacy_consent(local):
    factory, client = local
    empty = {"enabled": True, "subjects": ["物理", "语文"], "reason_code": "start_pilot"}
    headers = {"If-Match": "0", "x-actor": "3"}
    assert client.put(f"{ADMIN}/config", headers=headers, json=empty).status_code == 422
    assert _preferences(client).status_code == 409
    assert client.put(f"{ADMIN}/config", headers=headers, json={
        **empty, "all_students": "true",
    }).status_code == 422
    assert client.put(f"{ADMIN}/config", headers=headers, json={
        **empty, "student_ids": [1], "all_students": True,
    }).json()["all_students"] is True
    assert _preferences(client, notice=LEGACY, actor=2).status_code == 409
    assert _preferences(client, ai=True, notice=LEGACY).status_code == 422
    assert _preferences(client, ai=True, notice=None).status_code == 422
    assert _preferences(client, actor=2).status_code == 200
    # A prior client's enrollment is local-only, even while the all-school switch is on.
    response = client.put(f"{BASE_URL}/preferences", headers={"If-Match": "0"}, json={"record_enabled": True})
    assert response.json()["notice_version"] == LEGACY
    assert response.json()["ai_enabled"] is False
    assert _summary(client)["status"] == "no_evidence"
    assert _administrator(client).json()["status"] == "disabled"
    assert _preferences(client, revision=1, ai=True).json()["generation"] == 2

    assert _administrator(client, actor=4).status_code == 403
    assert _administrator(client, actor=2).status_code == 403
    assert _administrator(client, student=4).status_code == 404
    assert _administrator(client, student=12345).status_code == 404
    with factory.begin() as db:
        actor = db.get(User, 3)
        actor.is_active = False
    assert _administrator(client).status_code == 404


def test_ai_permission_can_be_withdrawn_while_paused_and_latest_revision_wins(local):
    factory, client = local
    _open(local, ai=True)
    pointer = _seed(factory, stem="8")
    assert worker.register(factory, pointer)
    job = worker.claim(factory)
    assert job is not None
    assert _configure(client, revision=1, enabled=False).status_code == 200
    assert _preferences(client, revision=0, ai=False).status_code == 409
    disable_ai = client.put(f"{BASE_URL}/preferences", headers={"If-Match": "1"}, json={"record_enabled": True})
    assert disable_ai.json()["record_enabled"] is True
    assert disable_ai.json()["ai_enabled"] is False
    assert disable_ai.json()["notice_version"] == V2
    assert disable_ai.json()["generation"] == 2
    assert _preferences(client, revision=1).headers["ETag"] == '"2"'
    assert _preferences(client, revision=1, ai=True).status_code == 409
    result = worker.finish(factory, job, worker.rules.classify(job.text, job.reply, context=job.context))
    assert result in {"lost", "failed"}
    assert _configure(client, revision=2).status_code == 200
    assert not worker.register(factory, pointer)
    assert _summary(client)["status"] == "no_evidence"
    assert _preferences(client, revision=2, ai=True).json()["generation"] == 3
    assert _preferences(client, revision=3, enabled=False).json()["ai_enabled"] is False
    with factory() as db:
        pref = db.get(Preference, 1)
        assert not pref.record_enabled and not pref.ai_enabled
        assert pref.record_since is None


def test_natural_dialogues_count_once_and_rebuild_after_correction(local, monkeypatch):
    factory, client = local
    _open(local, ai=True)
    # This wording needs the simulated AI goal, without a high-confidence cognitive label.
    utterance = "动量守恒的成立依据请用白话讲透一点。"
    inferred = []

    async def complete(receive):
        messages = receive()
        if messages is None:
            return None
        assert messages[1]["content"] == utterance
        inferred.append(messages[1]["content"])
        return json.dumps({"request_goal": "explain_concept", "confidence": "high", "evidence": utterance})

    def authorize(db, row, question):
        pref = db.get(Preference, row.student_id)
        return "fake-consent" if pref.ai_enabled and pref.notice_version == V2 and question.content == utterance else None

    collector = worker.QuestionProfileCollector(
        factory, help_goal_ai=help_ai.HelpGoalAI(profiles.now_utc() - timedelta(days=20), authorize, complete),
    )

    def classify(offset):
        pointer = _seed(factory, offset=offset, utterance=utterance)
        with monkeypatch.context() as clock:
            clock.setattr(profiles, "now_utc", lambda: pointer.source_at)
            assert worker.register(factory, pointer)
            assert asyncio.run(collector._process_job())[0] == "ready"
        return pointer

    first = classify(4)
    second = classify(3)
    _record_at_source(factory, _seed(factory, conversation_id=first.conversation_id, offset=2,
                                    utterance="速度方向为什么发生变化？"), monkeypatch)
    before = _summary(client)
    assert (before["distinct_tasks"], before["distinct_conversations"], before["known_conversations"]) == (0, 2, 2)
    assert before["status"] == "collecting"
    classify(1)
    ready = _summary(client)
    assert len(inferred) == 3
    assert ready["known_tasks"] == 0
    assert ready["known_conversations"] == 3
    assert ready["status"] == "ready"
    observation, = ready["observations"]
    assert observation["action"] == "explain_concept"
    assert observation["unit"] == "conversation"
    assert observation["supporting_tasks"] == 3
    assert "3次可核对的对话" in observation["description"]
    assert observation["after_hint"] is None
    assert "comparison" not in observation
    assert observation["rating"] is None
    assert utterance not in json.dumps(ready, ensure_ascii=False)
    assert _rate(client, observation["observation_id"], "accurate").status_code == 200

    with factory() as db:
        row = db.scalar(select(Evidence).where(Evidence.user_message_id == second.user_message_id))
        assert not row.problem_key
        assert row.evidence_json["segments"][0]["request_goal_method"] == help_ai.METHOD
    correction = client.patch(f"{BASE_URL}/evidence/{row.id}", headers={"If-Match": str(row.revision)},
                              json={"action": "correct", "reason_code": "wrong_source"})
    assert correction.status_code == 200
    assert "请求解释概念或原理" in correction.json()["actions"]
    collecting = _summary(client)
    assert collecting["status"] == "collecting"
    assert collecting["distinct_conversations"] == 2
    assert collecting["observations"] == []
    assert _rate(client, observation["observation_id"], "inaccurate").status_code == 409
    with factory() as db:
        retained, = db.scalars(select(Feedback)).all()
        assert retained.observation_id == observation["observation_id"] and retained.revision == 1
    classify(0)
    rebuilt, = _summary(client)["observations"]
    assert rebuilt["observation_id"] != observation["observation_id"]
    assert rebuilt["rating"] is None and rebuilt["feedback_revision"] == 0


def test_natural_questions_reject_represented_and_non_text_sources(local, monkeypatch):
    factory, client = local
    _open(local)
    first = _seed(factory, offset=4, utterance="嗯。", suggested=["速度方向为什么发生变化？"])
    _record_at_source(factory, first, monkeypatch)
    for pointer in (
        _seed(factory, conversation_id=first.conversation_id, offset=3, origin=(first.assistant_message_id, 0)),
        _seed(factory, offset=2, utterance="老师问速度方向为什么发生变化。"),
        _seed(factory, offset=1, utterance="题目要求：速度方向为什么发生变化？"),
    ):
        _record_at_source(factory, pointer, monkeypatch)
    attachment = _seed(factory, offset=1)
    with factory.begin() as db:
        db.get(Message, attachment.user_message_id).assets = [{"type": "synthetic-attachment"}]
    _record_at_source(factory, attachment, monkeypatch)
    assert _summary(client)["distinct_conversations"] == 0
    _questions(factory, monkeypatch)
    assert _summary(client)["distinct_tasks"] == 3
    assert _summary(client)["distinct_conversations"] == 0


def test_feedback_is_current_subject_owned_private_and_removable(local, monkeypatch):
    factory, client = local
    _open(local)
    ids = _questions(factory, monkeypatch)
    _questions(factory, monkeypatch, stems=False)
    summary = _summary(client)
    observations = {row.get("unit", "task"): row for row in summary["observations"]}
    task = observations["task"]["observation_id"]
    conversation = observations["conversation"]["observation_id"]
    assert task != conversation
    for actor, subject, expected in ((2, "物理", 409), (1, "语文", 409), (3, "物理", 403), (4, "物理", 403)):
        response = _rate(client, task, "inaccurate", actor=actor, subject=subject)
        assert response.status_code == expected
        assert response.headers["Cache-Control"] == "no-store"
    assert observations["task"]["feedback_revision"] == 0
    assert _rate(client, task, "accurate").json() == {
        "observation_id": task, "rating": "accurate", "feedback_revision": 1,
    }
    for _ in range(2):
        changed = _rate(client, task, "inaccurate", revision=1).json()
        assert changed["rating"] == "inaccurate" and changed["feedback_revision"] == 2
    assert _rate(client, conversation, "accurate").status_code == 200
    assert _rate(client, task, None, revision=2).json()["rating"] is None
    assert _rate(client, task, "inaccurate", revision=1).status_code == 409
    assert _rate(client, task, "accurate", revision=0).status_code == 409
    undone = next(o for o in _summary(client)["observations"] if o["observation_id"] == task)
    assert undone["rating"] is None and undone["feedback_revision"] == 3
    assert _rate(client, task, "accurate", revision=3).status_code == 200
    after = {row["observation_id"]: row["rating"] for row in _summary(client)["observations"]}
    assert after == {task: "accurate", conversation: "accurate"}
    assert _rate(client, task, "anything else").status_code == 422
    assert _rate(client, task, "accurate", subject="历史").status_code == 422

    admin = _administrator(client)
    assert admin.status_code == 200 and admin.headers["Cache-Control"] == "no-store"
    for row in admin.json()["observations"]:
        assert set(row) <= {"action", "description", "source_count", "supporting_tasks", "after_hint", "comparison", "unit"}
    assert task not in admin.text and conversation not in admin.text
    assert "evidence_ids" not in admin.text and "rating" not in admin.text and "速度方向" not in admin.text
    listed = client.get(f"{BASE_URL}/evidence", params=PHYSICS).json()["items"]
    target = next(row for row in listed if row["id"] == ids[0])
    assert "rating" not in target
    assert client.delete(f"{BASE_URL}/evidence/{target['id']}", headers={"If-Match": str(target["revision"])}).status_code == 204
    assert _rate(client, task, "inaccurate").status_code == 409
    assert _summary(client)["observations"][0]["rating"] == "accurate"
    assert client.delete(f"{BASE_URL}/evidence", params=PHYSICS, headers={"If-Match": "1"}).status_code == 204
    with factory() as db:
        assert db.scalars(select(Feedback)).all() == []


def test_withdrawn_feedback_keeps_revision_when_same_observation_disappears_and_returns(local, monkeypatch):
    factory, client = local
    _open(local)
    _questions(factory, monkeypatch, stems=False)
    original, = _summary(client)["observations"]
    assert original["feedback_revision"] == 0 and original["rating"] is None

    assert _rate(client, original["observation_id"], "accurate", revision=0).json() == {
        "observation_id": original["observation_id"], "rating": "accurate", "feedback_revision": 1,
    }
    assert _rate(client, original["observation_id"], None, revision=1).json() == {
        "observation_id": original["observation_id"], "rating": None, "feedback_revision": 2,
    }
    assert _rate(client, original["observation_id"], "accurate", revision=0).status_code == 409

    # Add a fourth evidence item so the original observation temporarily leaves the summary.
    extra_id = _record_at_source(factory, _seed(factory, offset=0, utterance="速度方向为什么发生变化？"), monkeypatch)
    expanded, = _summary(client)["observations"]
    assert expanded["observation_id"] != original["observation_id"]
    assert expanded["supporting_tasks"] == 4
    assert _rate(client, expanded["observation_id"], "accurate", revision=0).status_code == 200

    # Delete the added evidence item so the original observation returns with the same identifier.
    listed = client.get(f"{BASE_URL}/evidence", params=PHYSICS).json()["items"]
    extra_row = next(row for row in listed if row["id"] == extra_id)
    assert client.delete(
        f"{BASE_URL}/evidence/{extra_id}", headers={"If-Match": str(extra_row["revision"])},
    ).status_code == 204

    restored_summary = _summary(client)
    restored, = restored_summary["observations"]
    assert restored["observation_id"] == original["observation_id"]
    assert restored["rating"] is None and restored["feedback_revision"] == 2
    assert expanded["observation_id"] not in json.dumps(restored_summary, ensure_ascii=False)

    # Replaying the stale revision=0 write must be rejected and leave the rating withdrawn.
    assert _rate(client, original["observation_id"], "accurate", revision=0).status_code == 409
    after_replay, = _summary(client)["observations"]
    assert after_replay["observation_id"] == original["observation_id"]
    assert after_replay["rating"] is None and after_replay["feedback_revision"] == 2


def test_truncated_v2_uses_latest_120_for_dialogue_only(local, monkeypatch):
    factory, client = local
    _open(local)
    for i in range(3):
        _record_at_source(factory, _seed(factory, offset=4 + i, stem=str(i)), monkeypatch)
    # 121 eligible natural records plus three older task records.
    for i in range(121):
        _record_at_source(factory, _seed(factory, offset=1 if i % 2 else 2), monkeypatch)
    data = _summary(client)
    assert data["coverage_truncated"] is True
    assert data["distinct_tasks"] == 0
    assert data["distinct_conversations"] == data["known_conversations"] == 120
    observation, = data["observations"]
    assert observation["unit"] == "conversation"
    assert "近四周最近120条记录" in observation["description"]
    assert observation["source_count"] == 120
    assert "comparison" not in observation
    with factory.begin() as db:
        db.get(Preference, 1).notice_version = LEGACY
    legacy = _summary(client)
    assert legacy["coverage_truncated"] is True
    assert legacy["observations"] == []


def test_racing_pause_and_feedback_leave_no_rating_or_read_access(local, monkeypatch):
    factory, client = local
    _open(local, ai=True)
    _questions(factory, monkeypatch)
    observation, = _summary(client)["observations"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_rate, client, observation["observation_id"], "accurate")
        second = pool.submit(_preferences, client, 1, enabled=False, notice=None)
        assert second.result().status_code == 200
        assert first.result().status_code in {200, 409}
    assert _summary(client)["status"] == _administrator(client).json()["status"] == "disabled"
    with factory() as db:
        assert db.scalars(select(Feedback)).all() == []
    assert _preferences(client, revision=2, ai=True).status_code == 200
    assert _summary(client)["status"] == "no_evidence"
    assert _rate(client, observation["observation_id"], "inaccurate").status_code == 409


def test_administrator_response_rechecks_consent_after_aggregation(local, monkeypatch):
    factory, client = local
    _open(local)
    _questions(factory, monkeypatch)
    original = profiles.summary

    def revoke(*args, **kwargs):
        data = original(*args, **kwargs)
        if data["status"] == "ready":
            with factory.begin() as db:
                pref = db.get(Preference, 1)
                pref.record_enabled = False
                pref.revision += 1
        return data

    monkeypatch.setattr(profiles, "summary", revoke)
    assert _administrator(client).json()["status"] == "disabled"


@pytest.mark.parametrize("operation", ["delete_evidence", "correct_evidence", "delete_conversation"])
@pytest.mark.parametrize("admin", [False, True])
def test_summary_rechecks_changed_evidence_after_aggregation(local, monkeypatch, operation, admin):
    factory, client = local
    _open(local)
    ids = _questions(factory, monkeypatch, stems=False)
    initial = _administrator(client).json()
    assert initial["status"] == "ready"
    selected = client.get(f"{BASE_URL}/evidence", params=PHYSICS).json()["items"][0]
    assert selected["id"] in ids
    original = profiles.summary
    crossed = []

    def change_after_aggregation(*args, **kwargs):
        data = original(*args, **kwargs)
        if kwargs.get("evidence_snapshot") is not None and data["status"] == "ready":
            headers = {"If-Match": str(selected["revision"])}
            path = f"{BASE_URL}/evidence/{selected['id']}"
            if operation == "delete_evidence":
                assert client.delete(path, headers=headers).status_code == 204
            elif operation == "correct_evidence":
                assert client.patch(path, headers=headers, json={
                    "action": "correct", "reason_code": "wrong_source",
                }).status_code == 200
            else:
                with factory.begin() as db:
                    db.get(Conversation, selected["conversation_id"]).deleted_by_student_at = profiles.now_utc()
            crossed.append(operation)
            with factory() as db:
                assert db.get(Preference, 1).revision == 1
        return data

    monkeypatch.setattr(profiles, "summary", change_after_aggregation)
    stale = _administrator(client) if admin else client.get(BASE_URL, params=PHYSICS)
    assert crossed == [operation]
    assert stale.headers["Cache-Control"] == "no-store"
    assert stale.json()["observations"] == []
    assert stale.json()["distinct_conversations"] == 0
    assert _administrator(client).json()["status"] == "collecting"


def test_expired_feedback_is_removed_by_local_purge(local, monkeypatch):
    factory, client = local
    _open(local)
    _questions(factory, monkeypatch)
    observation, = _summary(client)["observations"]
    assert _rate(client, observation["observation_id"], "accurate").status_code == 200
    with factory.begin() as db:
        feedback = db.get(Feedback, observation["observation_id"])
        feedback.expires_at = profiles.now_utc()
    assert _summary(client)["observations"][0]["rating"] is None
    worker.QuestionProfileCollector(factory)._purge()
    with factory() as db:
        assert db.get(Feedback, observation["observation_id"]) is None


def test_alembic_round_trip_keeps_legacy_consent_and_revokes_trial(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'migration.db'}"
    monkeypatch.setattr(settings, "get_settings", lambda: settings.Settings(_env_file=None, DATABASE_URL=url))
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "backend" / "alembic"))
    engine = create_engine(url)
    Base.metadata.create_all(engine, tables=[
        table for table in Base.metadata.sorted_tables if not table.name.startswith("question_profile_")
    ])
    command.stamp(config, "20261221_0032")
    command.upgrade(config, "20261227_0034_qp")
    with engine.begin() as db:
        db.execute(text(
            "INSERT INTO question_profile_preferences "
            "(student_id, record_enabled, generation, revision, notice_version, subject_cutoffs) "
            "VALUES (101, 1, 1, 1, 'question-profile-p1', '{}')"
        ))
    command.upgrade(config, "head")
    assert inspect(engine).has_table(Feedback.__tablename__)
    with engine.begin() as db:
        assert db.scalar(text("SELECT ai_enabled FROM question_profile_preferences WHERE student_id=101")) == 0
        db.execute(text(
            "INSERT INTO question_profile_preferences "
            "(student_id, record_enabled, ai_enabled, generation, revision, notice_version, subject_cutoffs) "
            "VALUES (102, 1, 1, 2, 3, 'question-profile-trial-v2', '{}')"
        ))
        db.execute(text(
            "INSERT INTO system_configs (key, value, is_secret) VALUES "
            "('question_profile_pilot', :value, 0)"
        ), {"value": json.dumps({
            "enabled": True, "all_students": True, "subjects": ["物理"], "student_ids": [101],
            "revision": 1, "changed_at": "2026-01-01T00:00:00",
        })})
    command.downgrade(config, "20261227_0034_qp")
    assert not inspect(engine).has_table(Feedback.__tablename__)
    assert "ai_enabled" not in {col["name"] for col in inspect(engine).get_columns(Preference.__tablename__)}
    with engine.begin() as db:
        rows = db.execute(text(
            "SELECT student_id, record_enabled, generation, revision, notice_version "
            "FROM question_profile_preferences ORDER BY student_id"
        )).all()
        assert rows == [(101, 1, 1, 1, LEGACY), (102, 0, 3, 4, None)]
        config_after = json.loads(db.scalar(text("SELECT value FROM system_configs WHERE key='question_profile_pilot'")))
        assert "all_students" not in config_after
        assert config_after["enabled"] is False and config_after["revision"] == 2
        assert config_after["student_ids"] == [101]
    command.upgrade(config, "head")
    with engine.begin() as db:
        assert db.execute(text(
            "SELECT record_enabled, ai_enabled FROM question_profile_preferences WHERE student_id=102"
        )).one() == (0, 0)
    engine.dispose()
