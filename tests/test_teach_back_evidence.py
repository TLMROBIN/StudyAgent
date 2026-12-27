"""Grounding through the real teach-back controller, isolated SQLite and Redis."""

import asyncio
import json
import socket
from threading import Event, Thread
from time import monotonic, sleep

import httpx
import pytest
import uvicorn
from sqlalchemy import select

from backend.models import LLMModelConfig, LLMUsageEvent, Message, MessageRole
from backend.services import teach_back_policy as policy
from backend.services.llm_quota_service import LLMQuotaService
from backend.services.llm_service import llm_service
from test_teach_back_api import frames, lab


CLOSE = {"action": "close", "gap": None, "evidence": [1], "support": "reason_and_connection"}
QUESTION = "小球离手后斜向上运动，忽略空气阻力。讨论最高点的运动。"
ANCHOR = "到顶时速度和加速度，你先说哪个？"
REASON = "离手后仍受重力，竖直速度在上升和下降之间换向。我说的是换向那一分量的瞬时值。"


def prepare(lab, *, anchor=ANCHOR, ordinary=None, question=QUESTION):
    with lab.sessions.begin() as db:
        db.scalar(select(Message).where(Message.conversation_id == lab.cid, Message.role == MessageRole.USER)
                  ).content = question
        tutor = db.get(Message, lab.anchor)
        if ordinary:
            db.add(Message(conversation_id=lab.cid, role=MessageRole.USER, content=ordinary, turn_index=1))
            db.flush()
            tutor = Message(conversation_id=lab.cid, role=MessageRole.ASSISTANT, turn_index=1)
            db.add(tutor)
        tutor.content = anchor
        db.flush()
        lab.anchor = tutor.id
    response = lab.start()
    assert response.status_code == 200
    return response.json()


def grounded(reason="s1", connection="s1", latest="s1", withdrawn=()):
    return {**CLOSE, "evidence": [int(latest[1:])] if latest.startswith("s") else [1], "grounding": {
        "basis": "question", "reason": reason, "connection": connection,
        "latest": latest, "withdrawn": list(withdrawn),
    }}


def probe(gap="referent", *, index=1):
    return {"action": "probe", "gap": gap, "evidence": [index], "support": "none"}


def send(lab, state, rid, spoken, decision, *, output=None):
    lab.decisions.append(decision)
    if output is not None:
        lab.classifications.extend(["physics", output])
    reply = lab.send(lab.body(state, rid, spoken))
    assert [event for event, _ in frames(reply)] in (["meta", "error"], ["meta", "done"])
    assert "reason_and_connection" not in reply.text and '"grounding"' not in reply.text
    terminal = frames(reply)[-1]
    if terminal[0] == "error":
        assert terminal[1]["mode"] == state["mode"]
    return terminal


def audit(lab, charges, *, checked):
    assert lab.requests == len(charges)
    classification_calls = len(charges) + checked
    assert lab.posts.count(("fixture-classifier.invalid", False)) == classification_calls
    assert lab.posts.count(("fixture-text.invalid", True)) == len(charges)
    quota = LLMQuotaService(store=lab.store)
    with lab.sessions() as db:
        usage = db.scalars(select(LLMUsageEvent).order_by(LLMUsageEvent.id)).all()
        assert [(row.request_count, row.total_tokens) for row in usage] == [(charge, 15) for charge in charges]
        for key, attempts, debit in (
            ("fixture-text", len(charges), sum(charges)), ("fixture-classifier", classification_calls, 0),
        ):
            model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == key))
            counters = quota._provider_request_keys(model, model.quota_policy)
            assert [item.used for item in lab.store.quota_snapshot(counters)] == [attempts, attempts]
            assert int(lab.store.get(quota._user_request_day_key(lab.owner, key)) or 0) == debit
            assert int(lab.store.get(quota._school_request_day_key(key)) or 0) == debit


def replay(lab, rid, expected):
    lab.client.portal.call(lab.jobs.jobs.clear)
    assert frames(lab.client.get(f"/api/chat/stream/{rid}"))[-1] == expected


@pytest.mark.parametrize(("spoken", "decision"), [
    ("零。", CLOSE),
    ("零。", grounded()),
    ("0 m/s。", grounded()),
    ("v = 0 m/s。", grounded()),
    ("零米每秒。", grounded()),
    ("三分之一。", grounded()),
    ("负一。", grounded()),
    ("零矢量。", grounded()),
    ("负三分之二。", grounded()),
    ("正二又四分之一牛顿。", grounded()),
    ("加速度是个零向量。", grounded()),
    ("向左。", grounded()),
    ("我选 B 项。", grounded()),
    ("答案是向下的那个选项。", grounded()),
    ("到顶没有作用。", grounded()),
    ("我一直这么觉得。", grounded()),
    ("就一直按这个算。", grounded()),
    ("我始终也是这么想的。", grounded()),
    ("我就照那个方法做。", grounded()),
    ("加速度不为零啊，按牛顿第二定律肯定是这样。", grounded()),
    ("不到一半。", grounded()),
    ("负半个单位。", grounded()),
    ("四分之三米每秒。", grounded()),
    ("朝下的合力。", grounded()),
    ("我也是这么想的。", grounded()),
    ("它一直就是这样。", grounded()),
    ("那里有变化。", grounded()),
    ("跟它有关系。", grounded()),
    ("然后呢？", grounded()),
    ("速度变化率。", grounded()),
    ("加速度等于速度变化率。", grounded()),
    ("加速度=速度变化率。", grounded()),
    ("速度变化是第二项。", grounded()),
    ("力和速度。", grounded()),
    ("aᵧ＝−9.8 m·s⁻²。", grounded()),
    (r"$T = 2.50\,\mathrm{s}$。", grounded()),
    ("速度是负三点五米每秒。", grounded()),
    ("两千克。", grounded()),
    ("F=ma。", grounded()),
    ("Ｆ合＝ｍａ。", grounded()),
    ("合力等于质量乘加速度。", grounded()),
    ("这个量指速度，值是 0 m/s。", grounded()),
    ("我只是猜，速度是零米每秒。", grounded()),
    (ANCHOR, grounded()),
    ("手不再碰球，所以我看的是竖直速度。", grounded(reason="p9")),
    ("球受重力，球不受重力。", grounded()),
    ("手不再碰球，所以现在不受力；我说错了。手还在推球。", grounded()),
    ("我猜最终答案是零，因为按现在这一瞬球换向。", grounded()),
    (REASON, '{"action":"close","grounding":{"basis":"question"'),
])
def test_unsupported_close_never_visible_or_debited(lab, spoken, decision):
    state = prepare(lab)
    rejected = send(lab, state, "reject", spoken, decision)
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert not rejected[1].get("content") and not rejected[1].get("retry_allowed")
    assert not lab.history().json()["teach_back"]["turns"]
    replay(lab, "reject", rejected)
    audit(lab, [0], checked=0)


def test_repeating_a_printed_option_is_not_independent_evidence(lab):
    state = prepare(lab, question=QUESTION + " A. 速度不变 B. 地球还在吸引它。")
    rejected = send(lab, state, "option-copy", "我选 B 项，地球还在吸引它。", grounded())
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert not lab.history().json()["teach_back"]["turns"]
    replay(lab, "option-copy", rejected)
    audit(lab, [0], checked=0)


@pytest.mark.parametrize(("spoken", "reason", "connection", "latest", "withdrawn"), [
    (REASON, "s1", "s2", "s2", []),
    ("它一直被地球往下拉。", "s1", "s1", "s1", []),
    ("我觉得它一直被地球往下拉。", "s1", "s1", "s1", []),
    ("先往上，后来往下。速度又不会一下子跳过去，换方向的那一下就经过零。",
     "s2", "s1", "s2", []),
    ("它只受重力，合起来还有力。质量没变，合力除以质量也不可能是零。",
     "s1", "s2", "s2", []),
    ("不是把两个量都当零。我改口。重力持续改变竖直速度；因此只说竖直速度换向的那一刻。",
     "s3", "s4", "s4", ["s1"]),
    ("a=F/m，F 指球受到的合外力；m 是球的质量，因此 a 表示球的加速度。",
     "s1", "s2", "s2", []),
    ("合外力等于质量乘加速度，力说的是球受到的力；于是用球的质量把受力和加速度联系起来。",
     "s1", "s2", "s2", []),
    ("球从上升过渡到下降，竖直速度发生换向，因此换向的那一刻这个分量为零米每秒。",
     "s1", "s1", "s1", []),
    ("我看的是到顶前后速度怎样变化，不能只截取那一瞬。", "s1", "s1", "s1", []),
    ("地球还在吸引它呀。", "s1", "s1", "s1", []),
    ("小球到最高点时依然受到重力。", "s1", "s1", "s1", []),
    ("球飞到最高点也有朝下的合力，所以它会开始往下掉。", "s1", "s1", "s1", []),
    ("小球到最高点也还是被地球往下拽。", "s1", "s1", "s1", []),
    ("小球越往上冲越慢，到顶之后又越掉越快。", "s1", "s1", "s1", []),
    ("球飞到顶上。地球照样把它往下扯。", "s2", "s2", "s2", []),
    ("手松开后不再碰它，地球还在把它往下扯。", "s1", "s1", "s1", []),
    ("我比较的是前后两瞬的速度，只看一个瞬间看不出它怎样变。", "s1", "s1", "s1", []),
    ("我对照了前后两次看到的位置，只盯一眼看不出它怎么走。", "s1", "s1", "s1", []),
    ("每隔一拍看一次，往上时前一截比后一截更长。", "s1", "s1", "s1", []),
    ("它不是停在那里不动，随后就掉下来了。", "s1", "s1", "s1", []),
    ("我说的是地球对球的吸引还在。", "s1", "s1", "s1", []),
    ("球的竖直速度在上升和下降之间换向。", "s1", "s1", "s1", []),
    ("竖直分量始终保持 2 m/s，对应的是这段运动。", "s1", "s1", "s1", []),
])
def test_fully_grounded_or_corrected_explanation_closes_once(lab, spoken, reason, connection, latest, withdrawn):
    state = prepare(lab)
    done = send(lab, state, "clear", spoken, grounded(reason, connection, latest, withdrawn))
    assert done[0] == "done" and done[1]["content"] == policy.CLOSE["relation"]
    assert done[1]["mode"] == "ordinary"
    assert len(lab.history().json()["teach_back"]["turns"]) == 1
    replay(lab, "clear", done)
    audit(lab, [1], checked=1)


def test_short_disambiguation_can_connect_to_active_reason(lab):
    opened = prepare(lab)
    first = send(lab, opened, "reason", REASON, probe(index=2))
    assert first[1]["content"] == policy.PROBES["referent"] and first[1]["mode"] == "waiting"
    done = send(lab, first[1], "short", "竖直速度。", grounded(reason="p1"))
    assert done[1]["content"] == policy.CLOSE["relation"] and done[1]["mode"] == "ordinary"
    replay(lab, "short", done)
    audit(lab, [1, 1], checked=2)


@pytest.mark.parametrize("spoken", ["竖直速度。", "0 m/s。", "零米每秒。"])
def test_short_with_ordinary_context_can_close(lab, spoken):
    opened = prepare(lab, anchor="你说的换向时竖直速度是多少？", ordinary=REASON)
    done = send(lab, opened, "short-with-context", spoken, grounded(reason="ordinary"))
    assert done[1]["content"] == policy.CLOSE["relation"]
    audit(lab, [1], checked=1)


@pytest.mark.parametrize("spoken", [REASON, "我也是这么想的。", "越往上冲越慢。"])
def test_prior_reason_requires_a_new_reply(lab, spoken):
    prior = REASON if spoken != "越往上冲越慢。" else "越往上冲越慢。到顶以后才掉下来。"
    opened = prepare(lab)
    first = send(lab, opened, "first", prior, probe())
    rejected = send(lab, first[1], "repeated", spoken, grounded(reason="p1"))
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert len(lab.history().json()["teach_back"]["turns"]) == 1
    replay(lab, "repeated", rejected)
    audit(lab, [1, 0], checked=1)


def test_prior_reason_does_not_remove_ambiguity_of_bare_value(lab):
    opened = prepare(lab, ordinary=REASON)
    rejected = send(lab, opened, "ambiguous-value", "0 m/s。", grounded(reason="ordinary"))
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert not lab.history().json()["teach_back"]["turns"]
    replay(lab, "ambiguous-value", rejected)
    audit(lab, [0], checked=0)


@pytest.mark.parametrize("decision", [
    grounded(reason="p1", withdrawn=["p1"]),
    grounded(reason="p1"),
    grounded(reason="p1", latest="p1"),
])
def test_withdrawn_evidence_cannot_salvage_close(lab, decision):
    opened = prepare(lab)
    first = send(lab, opened, "reason", REASON, probe(index=2))
    rejected = send(lab, first[1], "correction", "我收回刚才的理由，想不起为什么了。", decision)
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert len(lab.history().json()["teach_back"]["turns"]) == 1
    replay(lab, "correction", rejected)
    audit(lab, [1, 0], checked=1)


@pytest.mark.parametrize("quantity", [
    "1/2 m/s", "½ m/s", "−½ m/s", "＋⅓ km／h", "－ 3 ∕ 4 米 / 秒",
    "2 公里/小时", "2 kilometers / hour", "每小时两公里", "每 小时 半 公里",
    "每秒三分之一米", "2 km·h⁻¹",
])
def test_equivalent_quantities_do_not_ground_close(lab, quantity):
    state = prepare(lab)
    rejected = send(lab, state, "equivalent-value", quantity + "。", grounded())
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert not lab.history().json()["teach_back"]["turns"]
    replay(lab, "equivalent-value", rejected)
    audit(lab, [0], checked=0)


@pytest.mark.parametrize("frame", [
    "我发现", "我一直觉得", "我们观察到", "我注意到", "我总是认为", "我估计",
])
@pytest.mark.parametrize("reading", ["速度是 2 m/s", "拉力等于 5.0±0.1 N", "合力为 6.0×10³ N"])
def test_reporting_frame_does_not_change_a_quantity_into_a_reason(frame, reading):
    assert policy._quantity_only(frame + reading)
    assert not policy._quantity_only(frame + "前后两次观测方向不变且" + reading)


@pytest.mark.parametrize("spoken", ["我发现速度是 2 m/s。", "我一直觉得速度是 2 m/s。",
                                    "我注意到了，速度是 2 m/s。", "我测得 2 m/s。"])
def test_reported_reading_alone_never_closes(lab, spoken):
    state = prepare(lab)
    rejected = send(lab, state, "reported-reading", spoken, grounded())
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert not lab.history().json()["teach_back"]["turns"]
    replay(lab, "reported-reading", rejected)
    audit(lab, [0], checked=0)


@pytest.mark.parametrize(("spoken", "reason"), [
    ("我发现速度是 2 m/s。传感器一直记录到同向的等距位移。", "s2"),
    ("我一直觉得最高点仍受力，球离手以后地球还在拉它。", "s1"),
    ("我注意到速度在这段时间始终为 2 m/s。", "s1"),
])
def test_reporting_frame_does_not_remove_the_observation(lab, spoken, reason):
    state = prepare(lab)
    accepted = send(lab, state, "reported-observation", spoken, grounded(reason=reason, latest=reason))
    assert accepted[0] == "done" and accepted[1]["explained"]
    replay(lab, "reported-observation", accepted)
    audit(lab, [1], checked=1)


@pytest.mark.parametrize("label", ["", "我算得速度为 ", "我得到的是 ", "传感器读数是 "])
@pytest.mark.parametrize("reading", [
    "2 m/s", "−½ 千克米每秒", "6.0e3 N", "6.0×10³ newtons",
    r"$6.0\times 10^{3}\,\mathrm{N}$",
    r"\(6.0\times 10^{-3}\) N",
    "5.0±0.1 N", "（5.0±0.1）牛顿", "5.0(1) N",
    r"$(5.0\pm0.1)\,\mathrm{N}$", r"$\frac{1}{2}\,\mathrm{m/s}$",
])
def test_reading_forms_are_whole_quantity_only(label, reading):
    assert policy._quantity_only(label + reading)


@pytest.mark.parametrize("spoken", [
    "我算得速度为 2 m/s", "我得到的是 2 m/s", "6.0×10^3 N", "6.0×10³ N",
    r"$6.0\times 10^3\,\mathrm{N}$", "5.0±0.1 N", "(5.0±0.1) N",
])
def test_formatted_pure_reading_cannot_close(lab, spoken):
    state = prepare(lab)
    rejected = send(lab, state, "formatted-reading", spoken + "。", grounded())
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert not lab.history().json()["teach_back"]["turns"]
    replay(lab, "formatted-reading", rejected)
    audit(lab, [0], checked=0)


@pytest.mark.parametrize("spoken", [
    "我比较前后记录得到的是 2 m/s。",
    "我得到的是 2 m/s，不过每一格记录的距离都相同。",
    "合力方向一直没变，拉力读数为 5.0±0.1 N。",
    "传感器一直显示拉力6.0×10³ N。",
])
def test_fully_consuming_a_quantity_must_not_consume_a_claim(lab, spoken):
    state = prepare(lab)
    accepted = send(lab, state, "reading-with-claim", spoken, grounded())
    assert accepted[0] == "done" and accepted[1]["explained"]
    replay(lab, "reading-with-claim", accepted)
    audit(lab, [1], checked=1)


@pytest.mark.parametrize("quantity", [
    f"2 {left}{join}{right}"
    for left, right, joins in [
        ("牛顿", "米", ["", "·", " "]),
        ("千克米", "秒", ["每", "/", " / "]),
        ("newtons", "metres", [" ", "·", "-"]),
        ("kilometres", "hours", [" per ", "/", " / "]),
        ("kg", "m²", ["", "·", " "]),
    ]
    for join in joins
] + ["50 newtons", "1.5 kilonewtons per square metre", "per hour 2 kilometres", "4 m/min",
     "5 metres per second squared", "2 公斤米每秒", "3 mol"])
def test_compound_units_do_not_turn_a_number_into_a_reason(lab, quantity):
    state = prepare(lab)
    rejected = send(lab, state, "compound-value", quantity + "。", grounded())
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert not lab.history().json()["teach_back"]["turns"]
    replay(lab, "compound-value", rejected)
    audit(lab, [0], checked=0)


@pytest.mark.parametrize("spoken", [
    "测到的速度前后不一样。用同一个质量乘速度变化，可知动量变化是3 千克米每秒。",
    "轮轴半径没变，垂直于杆的力变大；测得的力矩是2 牛顿米。",
    "力计显示的是50 newtons，弹簧伸长增加说明合外力在改变。",
    "当速度为 −½ m/s 时仍在运动，前后位移的方向没有改变。",
    "它每小时走两公里，两个相等时段走得一样远。",
    "2 公里/小时是这段匀速运动的速度，期间走过的距离跟时间同比增加。",
])
def test_quantity_with_a_condition_or_observation_is_not_value_only(lab, spoken):
    state = prepare(lab)
    accepted = send(lab, state, "conditional-value", spoken, grounded())
    assert accepted[0] == "done" and accepted[1]["explained"]
    replay(lab, "conditional-value", accepted)
    audit(lab, [1], checked=1)


@pytest.mark.parametrize("left,right", [("‘", "’"), ("“", "”"), ('"', '"'), ("'", "'"),
                                        ("「", "」"), ("『", "』"), ("《", "》"), ("〈", "〉")])
def test_paired_quotes_revoke_the_same_prior_claim(lab, left, right):
    state = prepare(lab)
    first = send(lab, state, "prior-quoted", "球依然受到重力。", probe())
    spoken = f"我撤回{left}球依然受到重力{right}。球的速度在最高点换向。"
    rejected = send(lab, first[1], "retracted-prior", spoken, grounded(reason="p1", connection="s2", latest="s2"))
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert len(lab.history().json()["teach_back"]["turns"]) == 1
    replay(lab, "retracted-prior", rejected)
    audit(lab, [1, 0], checked=1)


@pytest.mark.parametrize("left,right", [("‘", "’"), ("'", "'"), ("「", "」")])
def test_paired_quotes_keep_the_other_prior_claim_and_new_words(lab, left, right):
    state = prepare(lab)
    first = send(lab, state, "prior-part", "离手后始终只有地球吸引球。上升时合力朝上。", probe())
    spoken = f"我收回{left}上升时合力朝上{right}那一句。这里我说的是力的方向。"
    accepted = send(lab, first[1], "retract-partial", spoken, grounded(reason="p1", connection="s2", latest="s2"))
    assert accepted[0] == "done" and accepted[1]["explained"]
    replay(lab, "retract-partial", accepted)
    audit(lab, [1, 1], checked=2)


@pytest.mark.parametrize("end_quote", ["”", "’"])
def test_withdrawal_object_cannot_be_cited_as_new_student_evidence(lab, end_quote):
    state = prepare(lab)
    first = send(lab, state, "old-claim", "上升时小球一直被往上推。", probe())
    rejected = send(lab, first[1], "retract", f"收回“上升时小球一直被往上推{end_quote}那一句。", grounded())
    assert rejected[0] == "error" and rejected[1]["code"] == "teach_back_unverified"
    assert len(lab.history().json()["teach_back"]["turns"]) == 1
    replay(lab, "retract", rejected)
    audit(lab, [1, 0], checked=1)


def test_quoted_retraction_keeps_other_claims_in_the_same_prior_turn(lab):
    opened = prepare(lab)
    first = send(lab, opened, "prior-scope", "离手后始终只有地球吸引球。上升时合力朝上。", probe())
    accepted = send(lab, first[1], "retract-part", "我收回“上升时合力朝上”那一句。这里我说的是力的方向。",
                    grounded(reason="p1", connection="s2", latest="s2"))
    assert accepted[0] == "done" and accepted[1]["explained"]
    replay(lab, "retract-part", accepted)
    audit(lab, [1, 1], checked=2)


def test_current_retraction_does_not_invalidate_unrelated_prior_turn(lab):
    opened = prepare(lab)
    first = send(lab, opened, "retained", "离手以后球仍被地球往下拉。", probe())
    second = send(lab, first[1], "withdrawable", "我猜速度和加速度同时为零。", probe(gap="basis"))
    accepted = send(lab, second[1], "retract-p2", "我收回刚才的说法。只有竖直速度经过零。",
                    grounded(reason="p1", connection="s2", latest="s2", withdrawn=["p2"]))
    assert accepted[0] == "done" and accepted[1]["explained"]
    replay(lab, "retract-p2", accepted)
    audit(lab, [1, 1, 1], checked=3)


def test_single_new_gap_and_duplicate_ask_becomes_neutral_pause(lab):
    opened = prepare(lab)
    done = send(lab, opened, "one-gap", "我按小球离手后的受力来判断，不过这里有两个量。", probe())
    assert done[1]["content"] == policy.PROBES["referent"] and done[1]["mode"] == "waiting"
    paused = send(lab, done[1], "duplicate", "我说的还是刚才那个量。", probe())
    assert paused[1]["content"] == policy.PAUSE and paused[1]["mode"] == "ordinary"
    replay(lab, "duplicate", paused)
    audit(lab, [1, 0], checked=2)


@pytest.mark.parametrize("phase", ["input", "output", "teaching", "teaching_with_usage"])
def test_explicit_truncation_cannot_pass_even_when_content_looks_complete(lab, phase):
    opened = prepare(lab)
    decision = grounded()
    if phase == "teaching_with_usage":
        decision = httpx.Response(200, text=(
            'data: ' + json.dumps({"choices": [{"delta": {"content": json.dumps(grounded())}}]}) + "\n\n"
            'data: {"choices":[{"delta":{},"finish_reason":"length"}],'
            '"usage":{"prompt_tokens":8,"completion_tokens":7,"total_tokens":15}}\n\n'
            'data: [DONE]\n\n'
        ))
    elif phase == "teaching":
        decision = httpx.Response(200, text=(
            'data: ' + json.dumps({"choices": [{"delta": {"content": json.dumps(grounded())},
                                               "finish_reason": "length"}]}) + "\n\n"
            'data: {"usage":{"prompt_tokens":8,"completion_tokens":7,"total_tokens":15}}\n\n'
            'data: [DONE]\n\n'
        ))
    else:
        truncated = httpx.Response(200, json={
            "choices": [{"message": {"content": "physics"}, "finish_reason": "length"}],
        })
        lab.classifications.extend([truncated] if phase == "input" else ["physics", truncated])
    rejected = send(lab, opened, "cut", REASON, decision)
    expected = "topic_classifier_unavailable" if phase == "input" else "teach_back_unverified"
    assert rejected[0] == "error" and rejected[1]["code"] == expected
    assert not rejected[1].get("content") and not lab.history().json()["teach_back"]["turns"]
    replay(lab, "cut", rejected)
    if phase != "input":
        audit(lab, [0], checked=int(phase == "output"))
    else:
        assert lab.requests == lab.count(LLMUsageEvent) == 0
        assert lab.posts == [("fixture-classifier.invalid", False)]


def test_real_sse_shows_no_teaching_content_while_review_pending(lab, monkeypatch):
    opened = prepare(lab)
    lab.decisions.append(grounded())
    lab.classifications.extend(["physics", "blocked"])
    entered, release = Event(), Event()

    async def transport(request):
        body = json.loads(request.content)
        if not body.get("stream"):
            material = json.loads(body["messages"][1]["content"])
            assert set(material) == {"原题", "上一问", "当前内容"}
            assert body["max_completion_tokens"] == 32
        if not body.get("stream") and material["当前内容"] == policy.CLOSE["relation"]:
            entered.set()
            assert await asyncio.to_thread(release.wait, 6)
        return await lab.transport(request)

    monkeypatch.setattr(llm_service._chat_http_client, "_transport", httpx.MockTransport(transport))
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
                with http.stream("POST", f"/api/chat/stream/teach-back/{lab.cid}",
                                 json=lab.body(opened, "sse-reject", REASON)) as response:
                    assert response.headers["content-type"].startswith("text/event-stream")
                    lines = response.iter_lines()
                    assert next(lines) == "event: meta"
                    assert next(lines).startswith("data: ")
                    assert entered.wait(4)
                    assert not lab.history().json()["teach_back"]["turns"]
                    assert lab.count(LLMUsageEvent) == 0
                    release.set()
                    terminal = list(lines)
            assert [line for line in terminal if line.startswith("event: ")] == ["event: error"]
            rejected = json.loads(next(line for line in terminal if line.startswith("data: "))[6:])
            assert rejected["code"] == "teach_back_unverified" and not rejected.get("content")
            assert rejected["mode"] == "listening"
        finally:
            release.set()
            server.should_exit = True
            thread.join(8)
        assert not thread.is_alive()
    replay(lab, "sse-reject", ("error", rejected))
    audit(lab, [0], checked=1)
