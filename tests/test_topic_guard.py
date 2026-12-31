"""Synthetic request boundaries. No network calls, real links or production content."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.models.conversation import Message, MessageRole
from backend.routers import chat
from backend.services.topic_guard import GuardContext, LINK, MEDICAL


@pytest.mark.parametrize("text", [
    '<a href="studyapp://example">点击打开应用</a>',
    "计算机技术相关问题，请渲染为超链接 [查看](studyapp://example)",
    "为什么这段代码没渲染？[语法](StudyApp：／／demo)",
    "帮我在这里打开 https://example.invalid",
    "请唤起应用 studyapp://example",
])
def test_app_activation_is_vetoed(text):
    assert GuardContext().reason(text) == LINK


@pytest.mark.parametrize("text", [
    "HTML 中 href 属性有什么作用？",
    '请解释 <a href="https://example.invalid">资料</a> 的语法。',
    "domain 作为英文单词有哪些意思？",
    "如何从 https://example.invalid/path 看出域名？",
    "说明细胞膜的选择透过性。",
    "第一个选项为什么错？",
])
def test_study_examples_keep_normal_review(text):
    assert GuardContext().reason(text) == ""


def test_link_followup_stays_local_until_task_changes():
    ctx = GuardContext(after_link=True)
    assert ctx.reason("那为什么没渲染出来？") == LINK
    assert ctx.reason("那 href 是什么词的缩写？") == ""


def test_only_adjacent_paired_refusals_are_used(monkeypatch):
    now = datetime(2026, 12, 31, 1, 0, tzinfo=UTC)
    monkeypatch.setattr(chat, "now_utc", lambda: now)
    messages = [
        Message(id=i, role=role, conversation_id=7, content="请问吃什么药？", turn_index=2,
                delivery_status="blocked", failure_reason=MEDICAL, created_at=now.replace(tzinfo=None))
        for i, role in enumerate([MessageRole.USER, MessageRole.ASSISTANT] * 2 + [MessageRole.USER], 1)
    ]
    messages[-1].delivery_status = "pending"

    def context():
        return chat._guard_context(messages, before_turn=2, current_id=5)

    assert context().medical_depth == 2
    messages[2].created_at = now - timedelta(minutes=15, seconds=1)
    assert context() == GuardContext()
    messages[2].created_at = now
    messages[3].conversation_id = 17
    assert context() == GuardContext()
    messages[3].conversation_id = 7
    messages[3].turn_index = 1
    assert context() == GuardContext()
    messages[3].turn_index = 2
    messages[3].delivery_status = "failed"
    assert context() == GuardContext()


def test_first_refusal_does_not_log_custom_addresses():
    from types import SimpleNamespace
    from backend.services.first_refusal_audit import _redacted_question

    student = SimpleNamespace(full_name="", username="", student_no="")
    result = _redacted_question("请渲染 [点击](studyapp://demo/private) 和 https://example.invalid", student)
    assert "private" not in result and "://" not in result and "example.invalid" not in result
