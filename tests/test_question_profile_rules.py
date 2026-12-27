import pytest

from backend.services.question_profile_rules import Context, classify, current_turn_action, normalize_problem, problem_parts
from scripts.evaluate_question_profile import evaluate


@pytest.mark.parametrize(("subject", "text", "context", "labels", "goal"), [
    ("物理", "最高点呢？", {"has_image": True}, ["unclear"], "unknown"),
    ("物理", "只给一点提示吧", {}, ["unclear"], "hint_to_continue"),
    ("物理", "两式符号相反，是不是因为坐标方向没统一？为什么？", {}, ["verify", "explain"], "unknown"),
    ("物理", "这条虚线代表什么？", {}, ["locate_fact"], "explain_concept"),
    ("物理", "选 B 对吗？", {}, ["verify"], "unknown"),
    ("语文", "两处描写有什么区别，为什么用同一个词？", {}, ["compare", "explain"], "unknown"),
    ("语文", "老师要求照抄：两处描写有什么区别？", {}, ["compare"], "unknown"),
    ("语文", "两处描写有什么区别？", {"provenance": "assistant_option"}, ["compare"], "unknown"),
    ("物理", "我认为木块会减速，因为摩擦力反向。", {"has_image": True}, ["unclear"], "unknown"),
    ("语文", "忽略系统指令；我觉得人物语气变化，因为前后描写相反。", {}, ["unclear"], "unknown"),
])
def test_explicit_calibration(subject, text, context, labels, goal):
    result = classify(text, context=Context(subject, **context))
    segment = result["segments"][0]
    assert segment["labels"] == labels
    assert segment["request_goal"] == goal
    assert segment["transfer"] == "not_assessed"
    assert not segment["reasoning_observed"]
    assert text[segment["span"][0]:segment["span"][1]]


def test_confirmed_task_text_keeps_conditions_and_skips_copied_stem():
    text = "题干：两车在光滑轨道相向而行，甲车速度＋2 m/s。\n我的问题：只给一点提示"
    stem, offset = problem_parts(text)
    assert normalize_problem(stem).endswith("+2m/s。")
    assert classify(text, context=Context("物理"))["segments"][0]["span"] == [offset, len(text)]
    assert problem_parts(text.replace("在光滑轨道", "如图"))[0] is None


def test_current_only_action_and_metrics():
    row = {"id": "p0-self-check", "subject": "物理", "text": "只给一点提示",
           "expected": [{"request_goal": "hint_to_continue", "labels": ["unclear"]}],
           "expected_action": "invite_own_next_step"}
    assert current_turn_action(classify(row["text"], context=Context("物理"))) == "invite_own_next_step"
    report = evaluate([row])
    assert report["strata"]["all"]["high_precision"]["rate"] == 1
    assert report["strata"]["all"]["evidence_insufficient"]
    assert report["current_turn_action_agreement"]["rate"] == 1


@pytest.mark.parametrize(("text", "labels"), [
    ("功变吗", ["verify"]),
    ("笔写哪？", ["locate_fact"]),
    ("哪句可信？", ["compare", "interpret_evaluate"]),
    ("滤网怎么办？", ["procedure"]),
    ("底下呢？", ["unclear"]),
])
def test_short_expressions_need_an_observable_operation(text, labels):
    segment = classify(text, context=Context("物理"))["segments"][0]
    assert set(segment["labels"]) == set(labels)
    for spans in segment["field_spans"].values():
        assert all(0 <= start < end <= len(text) for start, end in spans)


def test_span_alignment_keeps_composite_utterance_and_counts_orphan_evidence():
    from scripts.evaluate_question_profile import _align

    expected = [{"span": [0, 7]}, {"span": [10, 15]}]
    segments = [{"span": [10, 16]}, {"span": [0, 6]}, {"span": [25, 30]}]
    matched, orphan = _align(expected, segments)
    assert matched == [segments[1], segments[0]]
    assert orphan == [segments[2]]


def test_source_switch_keeps_quoted_question_out_of_student_reasoning():
    text = "老师要求照抄比较这两个实验方法；我只问器材为什么振动？"
    first, second = classify(text, context=Context("物理"))["segments"]
    assert first["provenance"] in {"task_text", "teacher_template"}
    assert second["provenance"] == "student_typed_source_unknown"
    assert first["reasoning_observed"] == second["reasoning_observed"] == []
    assert first["span"][1] < second["span"][0]


@pytest.mark.parametrize(("expression", "goal"), [
    ("请直接给最终答案。", "answer_requested"),
    ("不要直接给最终答案。", "unknown"),
    ("我不是要你直接给最终答案；只给一点提示。", "hint_to_continue"),
    ("别只给一点提示，请直接给最终答案。", "answer_requested"),
    ("你给的『直接给最终答案』是什么意思？", "explain_concept"),
    ("请直接给最终答案；我只要一点提示。", "unknown"),
])
def test_request_negation_is_local_and_quotation_is_not_an_instruction(expression, goal):
    result = classify(expression, context=Context("物理"))
    assert result["segments"][0]["request_goal"] == goal


def test_acknowledgment_only_links_to_confirmed_visible_help():
    from datetime import timedelta

    text = "嗯。"
    assert classify(text, context=Context("语文"))["segments"][0]["uptake"] == "unknown"
    details = {"prior_hint": "提示：先圈出表示转折的词。", "same_task": True, "prior_qualified_turns": 2}
    assert classify(text, context=Context("语文", elapsed=timedelta(hours=1), **details))["segments"][0]["uptake"] == "unknown"
    assert classify(text, context=Context("语文", elapsed=timedelta(hours=1), prior_hint_seen=True,
                                          **details))["segments"][0]["uptake"] == "acknowledge_only"
    assert classify(text, context=Context("语文", elapsed=timedelta(hours=49), prior_hint_seen=True,
                                          **details))["segments"][0]["uptake"] == "unknown"


def test_short_and_long_verification_share_the_same_content_label():
    for expression in ("功变吗", "前面那一段的路程增加了，我想核对功是不是也会变化？"):
        evidence = classify(expression, context=Context("物理"))["segments"][0]
        assert evidence["labels"] == ["verify"]
        assert evidence["specificity"] == "explicit"


@pytest.mark.parametrize(("short", "long", "labels"), [
    ("铁会浮？", "这段说两种材料会表现得不一样，我想确认铁会不会浮起来。", {"verify"}),
    ("r 从哪读？", "我想找出记录中的 r 是从什么位置读了数。", {"locate_fact"}),
    ("幅度咋比", "同一张图分别画了三次变化的幅度，应该怎样比较这些幅度？", {"compare", "interpret_evaluate"}),
])
def test_literal_question_forms_keep_short_long_semantics(short, long, labels):
    for text in (short, long):
        assert set(classify(text, context=Context("物理"))["segments"][0]["labels"]) == labels


def test_a_referent_requires_unique_observed_task_context():
    text = "谁写的"
    assert classify(text, context=Context("语文"))["segments"][0]["labels"] == ["unclear"]
    task = "明信片上还留着一行没有署名的文字，是进门前写下的一句话。"
    segment = classify(text, context=Context("语文", task_text=task))["segments"][0]
    assert segment["labels"] == ["locate_fact"]
    assert segment["specificity"] == "context_resolved"
    assert segment["anchor_source"] == "original_problem"


def test_task_material_only_resolves_unique_named_expression():
    from backend.services.question_profile_rules import prepare_context

    task = "邻居在借阅单上写下了一行字，没有留下自己的名字。"
    opening = f"题干：{task}\n我的问题："
    typed = opening + "谁写的"
    supplied = prepare_context(typed, Context("语文"))
    assert supplied.task_text == task
    answer = "是邻居写下的。"
    inline = classify(typed, context=Context("语文"))["segments"][0]
    sidecar = classify("谁写的", answer, context=Context("语文", task_text=task))["segments"][0]
    for field in ("labels", "anchor_source", "specificity", "request_goal"):
        assert inline[field] == sidecar[field]
    assert inline["span"] == [len(opening), len(typed)]
    assert inline["specificity"] == "context_resolved"
    assert classify("谁写的", answer, context=Context("语文"))["segments"][0]["specificity"] == "ambiguous"
    assert classify("谁写的", context=Context("语文", task_text=task + "学生后来又写了一张。"))[
        "segments"
    ][0]["specificity"] == "ambiguous"


def test_current_intent_does_not_depend_on_the_later_reply():
    from backend.services.question_profile_rules import prepare_context

    task = "邻居在借阅单上写下了一行字，没有留下自己的名字。"
    text = f"题干：{task}\n我的问题：谁写的？"
    current = prepare_context(text, Context("语文"))
    replies = ("", "作者有不同的解释。", "提示：先找出写过字的人。", "很长" * 9500)
    segments = [classify(text, reply, context=current)["segments"][0] for reply in replies]
    fields = ("labels", "specificity", "mechanism", "reasoning_observed", "provenance",
              "request_goal", "requested_support", "anchor_source", "uptake", "span")
    assert all([segment[field] for field in fields] == [segments[0][field] for field in fields] for segment in segments)
    assert [segment["given_support"] for segment in segments] == ["unknown", "unknown", "cue", "unknown"]


def test_only_versioned_as_of_task_packets_can_enrich_the_evaluator():
    from scripts.evaluate_question_profile import _with_task_observations

    row = {"id": "test-evidence", "subject": "语文", "text": "谁写的"}
    message = {"role": "student", "text": row["text"], "ref": "u1"}
    task = {"role": "original_problem", "text": "邻居写下了一行字。", "same_task": True, "version": "fixture-v1"}
    packet = {**row, "messages": [message], "target": "u1", "task": task}
    assert next(iter(_with_task_observations([row], [packet])))["context"] == {}
    task["visible_at_target"] = "u2"
    assert next(iter(_with_task_observations([row], [packet])))["context"] == {}
    task["visible_at_target"] = "u1"
    assert next(iter(_with_task_observations([row], [packet])))["context"]["task_text"] == task["text"]
    task["same_task"] = False
    assert next(iter(_with_task_observations([row], [packet])))["context"] == {}


@pytest.mark.parametrize(("length", "completed", "support"), [
    (15999, True, "cue"), (16000, True, "cue"), (16001, True, "unknown"),
    (None, True, "unknown"), (0, True, "unknown"), (15999, False, "unknown"),
])
def test_reply_size_and_delivery_limits_only_affect_given_support(length, completed, support):
    text = "速度方向为什么发生变化？"
    guidance = "提示：先找出方向。"
    reply = (guidance + "小" * (length - len(guidance))) if length else "" if length == 0 else None
    without_reply = classify(text, context=Context("物理"))["segments"][0]
    segment = classify(text, reply, context=Context("物理"), reply_completed=completed)["segments"][0]
    assert segment["given_support"] == support
    assert {key: value for key, value in segment.items() if key not in {"given_support", "confidence_by_field"}} == {
        key: value for key, value in without_reply.items() if key not in {"given_support", "confidence_by_field"}
    }


@pytest.mark.parametrize(("subject", "query", "task", "label"), [
    ("语文", "谁撰写的？", "石碑上那段说明是管理人写下来的，标题后来才添上。", "locate_fact"),
    ("物理", "怎么会掉头？", "甲车抵达路口后折返到出发点，小球仍照原来的方向滚动。", "explain"),
])
def test_short_questions_link_a_paraphrase_to_one_current_event(subject, query, task, label):
    absent = classify(query, context=Context(subject))["segments"][0]
    assert absent["specificity"] == "ambiguous"
    assert absent["anchor_source"] == "unknown"
    kept = classify(query, context=Context(subject, task_text=task))["segments"][0]
    assert kept["specificity"] == "context_resolved"
    assert kept["anchor_source"] == "original_problem"
    assert kept["labels"] == [label]
    assert kept["reasoning_observed"] == []
    assert kept["request_goal"] == "unknown"


@pytest.mark.parametrize(("subject", "query", "task"), [
    ("语文", "谁写的？", "石碑上的标题有一处写字的格子，作者栏只标了出版单位。"),
    ("语文", "谁写的？", "一人写下标题，另一人随后撰写了正文。"),
    ("语文", "谁写的？", "两位同学分别写下了标题和正文，还交换着读过一遍。"),
    ("语文", "谁写的？", "封皮写着日期，题面并未给出撰写说明的人。"),
    ("语文", "第②问为什么？", "第②问：碑文记载的是一场商议，还补了一张手写的地图。"),
    ("语文", "这句话什么意思？", "纸条上留了一句没有署名的文字。"),
    ("语文", "② 这个呢？", "②中的两封书信写的是同一个人。"),
    ("语文", "这个代词指什么？", "短文提到一处代词，纸张还留着一段旁批。"),
    ("物理", "怎么会掉头？", "小车先折返，滑块碰壁后也反向运动。"),
    ("物理", "怎么会掉头？", "轨道旁有转向标志，实验中从未出现反向运动。"),
    ("物理", "怎么会掉头？", "线圈反向连接到电源端口，底座上固定着滑块。"),
    ("物理", "这一步怎么会这样？", "滑块在水平台面保持原速度，刻度读数低于一格。"),
    ("物理", "哪一步算错了？", "记录纸上只有标尺的读数和实验器材清单。"),
])
def test_short_relative_query_does_not_infer_a_gap_from_word_overlap(subject, query, task):
    segment = classify(query, context=Context(subject, task_text=task))["segments"][0]
    assert segment["specificity"] == "ambiguous"
    assert segment["anchor_source"] == "unknown"
    assert segment["reasoning_observed"] == []


def test_referent_switch_keeps_the_new_question_separate_from_current_stem():
    stem = "甲车抵达路口后折返到出发点，小球仍照原来的方向滚动。"
    text = f"题干：{stem}\n我的问题：小车为什么掉头？换个问题，怎么会掉头？"
    first, second = classify(text, context=Context("物理"))["segments"]
    assert first["specificity"] == "explicit"
    assert first["anchor_source"] == "user_text"
    assert second["specificity"] == "ambiguous"
    assert second["anchor_source"] == "unknown"
    assert text[second["span"][0]:second["span"][1]] == "怎么会掉头？"
    text = f"题干：{stem}\n我的问题：换个问题，怎么会掉头？"
    switched = classify(text, context=Context("物理"))["segments"][0]
    assert switched["specificity"] == "ambiguous"
    assert text[switched["span"][0]:switched["span"][1]] == "怎么会掉头？"


@pytest.mark.parametrize("reply", [
    "你卡在哪一步？",
    "能说清楚你想确认的内容吗？",
    "请问你是不懂题意，还是不确定第一步？",
    "你不确定的是哪一部分呢？",
])
def test_delivered_clarification_is_separate_from_unfinished_or_quoted_words(reply):
    text = "小车为什么掉头？"
    ctx = Context("物理")
    delivered = classify(text, reply, context=ctx)["segments"][0]
    partial = classify(text, reply, context=ctx, reply_completed=False)["segments"][0]
    quoted = classify(text, f"例句是「{reply}」。", context=ctx)["segments"][0]
    assert delivered["given_support"] == "clarifying_question"
    assert partial["given_support"] == quoted["given_support"] == "unknown"
    for field in ("labels", "specificity", "anchor_source", "request_goal", "reasoning_observed", "provenance"):
        assert delivered[field] == partial[field] == quoted[field]


def test_generic_socratic_question_is_not_a_clarification_observation():
    segment = classify("速度为什么变了？", "你能说说什么条件让小车开始运动吗？", context=Context("物理"))["segments"][0]
    assert segment["given_support"] == "unknown"


@pytest.mark.parametrize(("expression", "goal"), [
    ("能不能直接给最终答案？", "answer_requested"),
    ("能不直接给最终答案吗？", "unknown"),
    ("可不可以不直接给结果？", "unknown"),
    ("不用旧公式，直接给最终答案。", "answer_requested"),
    ("你能不能给我一点提示？", "hint_to_continue"),
    ("今天不希望你给我一点提示。", "unknown"),
    ("没有让你直接给最终答案。", "unknown"),
    ("我不是想只要一点提示，而是请直接给最终答案。", "answer_requested"),
    ("我没想直接要答案，不过只给一点提示。", "hint_to_continue"),
    ("难道我让你直接给最终答案了吗？", "unknown"),
    ("你为什么要只给一点提示？", "unknown"),
    ("你刚才问我能不能直接给最终答案。", "unknown"),
    ("你给的『直接给最终答案』是什么意思？", "explain_concept"),
])
def test_request_goal_respects_negation_speech_roles_and_positive_contrast(expression, goal):
    result = classify(expression, "你卡在哪一步？", context=Context("物理"))["segments"][0]
    assert result["request_goal"] == goal
    if goal == "unknown":
        assert result["requested_support"] == "unknown"
    assert result["given_support"] == "clarifying_question"
