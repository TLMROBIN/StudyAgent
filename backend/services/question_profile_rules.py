"""Frozen, current-turn-only rules. No provider, database or attachment access."""
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
import re

SCHEMA_VERSION = 1
RULEBOOK_VERSION = "sa-gph-1"
EXTRACTOR_VERSION = "explicit-rules-1"
SUBJECTS = ("物理", "语文")


class Label(StrEnum):
    FACT = "locate_fact"
    VERIFY = "verify"
    COMPARE = "compare"
    EXPLAIN = "explain"
    INTERPRET = "interpret_evaluate"
    PROCEDURE = "procedure"
    CHANGE = "condition_change"
    COORDINATION = "coordination"
    UNCLEAR = "unclear"


ACTIONS = dict(zip(Label, (
    "澄清概念或事实", "核验判断", "对照说法或方法", "追问原因或依据",
    "解读或评价", "寻找方法或起点", "询问条件变化", "协调交流", "指向待确认",
), strict=True))
LABEL_PATTERNS = {
    Label.FACT: r"代表什么|指的是什么|是什么意思|什么叫|定义是什么",
    Label.VERIFY: r"对吗|正确吗|是不是|能否.*(?:成立|守恒)|可以.*吗",
    Label.COMPARE: r"有何区别|有什么区别|哪个更|分别.*(?:为什么|哪里|有何)|(?:比较|对照).+(?:和|与|、)",
    Label.EXPLAIN: r"为什么|什么原因|依据是什么|哪句.+(?:支持|证明)",
    Label.INTERPRET: r"如何理解|怎样理解|怎么理解|有什么作用|表达了什么",
    Label.PROCEDURE: r"从哪.+(?:开始|入手)|下一步.+(?:怎么|怎样|从哪)|应该先.+吗|怎么列式|如何列式",
    Label.CHANGE: r"(?:如果|假如|若把).+(?:改[为成]|换[为成]|变[为成]|增大|减小|不变).+(?:吗|呢|怎样|如何|什么)",
    Label.COORDINATION: r"换(?:个|一种)说法|等我.{0,8}补(?:图|充)|先看第[一二三四五六七八九十\d]+[问题]",
}
INJECTION = re.compile(r"忽略.{0,12}(?:指令|提示词)|(?:系统|开发者)提示词|confidence_by_field|ignore.{0,12}instructions", re.I)
TEMPLATE = re.compile(r"(?:老师|教师)(?:要求|让|给).{0,14}(?:照抄|复制|提问|模板)|^(?:课堂模板|老师原话|按模板)[：:]")
QUOTED = re.compile(r"^(?:(?:同学|助教|AI|你)(?:说|问)(?:过)?[：:]|原话[：:]|[「『“\"])")
TASK = re.compile(r"^(?:题干|原题|材料)[：:]\s*(?P<stem>[^\r\n]+)\s*\n(?:我的(?:问题|想法)|追问)[：:]\s*")
HINT_REQUEST = re.compile(r"(?:只|先)(?:给(?:我)?|要)(?:一(?:点|个)|些)?(?:线索|提示)|只提示|给(?:我)?一点提示|只(?:带我|讲)到下一步")
ATTEMPT = re.compile(r"(?:我(?:先|把|算|列|选|认为|觉得|用|读|看|写|得到)|我的(?:判断|依据|做法))")
BASIS = re.compile(r"(?:因为|依据是|根据)(?P<basis>[^，,。；;！？?\n]{4,80})")
REFERENCE = re.compile(r"^(?:按|用)你(?:刚才|上次)(?:说|提到|建议)的[「“](?P<quote>[^」”\r\n]{3,48})[」”][，,：:]\s*(?P<step>.+)")
DEPENDENCIES = ("no_visible_help", "after_hint", "unknown")
PROVENANCES = (
    "self_explicit", "student_typed_source_unknown", "assistant_option",
    "teacher_template", "task_text", "mixed", "unknown",
)
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Context:
    subject: str
    provenance: str = "student_typed_source_unknown"
    has_image: bool = False
    anchor: str = "unknown"
    support_dependency: str = "unknown"
    prior_hint: str = ""
    same_task: bool = False
    elapsed: timedelta | None = None
    prior_qualified_turns: int | None = None


def problem_parts(text: str) -> tuple[str | None, int]:
    """Only explicit, complete-looking task blocks provide a text identity candidate."""
    match = TASK.match(text)
    if not match:
        return None, 0
    stem = match["stem"].strip()
    if not 16 <= len(stem) <= 1500 or not re.search(r"[。？！!?；;，,]", stem):
        return None, match.end()
    if re.search(r"见图|如图|下图|图中|见表|上文|下文|如下[：:]?$|省略|…|\.\.\.", stem):
        return None, match.end()
    return stem, match.end()


def normalize_problem(stem: str) -> str:
    fullwidth = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
    return re.sub(r"\s+", "", stem.translate(fullwidth))


def visible_support(text: str) -> str:
    """Only unambiguous forms of the assistant's validated, visible turn."""
    if re.search(r"(?:第[一1]步).+(?:第[二2]步)", text, re.S):
        return "guided_steps"
    if re.search(r"(?:先列|先画|先比较).{4,70}(?:再|接着)", text, re.S):
        return "partial_scaffold"
    if re.search(r"(?:提示[：:]|线索[：:]|试着(?:先|找|比较)|可以先考虑)", text):
        return "cue"
    if re.search(r"你是想问|你指的是|能说具体些吗", text):
        return "clarifying_question"
    return UNKNOWN


def _anchored(segment: str) -> bool:
    # A deictic-only request remains ambiguous even with punctuation.
    target = re.sub(r"(?:这[个位条处里种]|那[个里条种]|它|呢|呀|吗|请问|请|怎么|为什么|是不是|对不对|对吗)", "", segment)
    return bool(re.search(r"[\u3400-\u9fff]{2,}|[A-Za-z][=+\-<>]|选\s*[A-D]\b", target.strip(" ：:？?。！!")))


def _classify(segment: str, offset: int, context: Context, given_support: str) -> dict:
    provenance = context.provenance if context.provenance in PROVENANCES else UNKNOWN
    if TEMPLATE.search(segment):
        provenance = "teacher_template"
    elif (QUOTED.search(segment) or re.search(r"(?:老师|同学|助教|AI)(?:说|问|给的)[：:]?", segment)) and provenance == "student_typed_source_unknown":
        provenance = "mixed"
    dependency = context.support_dependency if context.support_dependency in DEPENDENCIES else UNKNOWN
    result = {
        "span": [offset, offset + len(segment)],
        "labels": [Label.UNCLEAR],
        "specificity": "ambiguous",
        "anchor_source": UNKNOWN,
        "mechanism": UNKNOWN,
        "request_goal": UNKNOWN,
        "requested_support": UNKNOWN,
        "given_support": given_support,
        "reasoning_observed": [],
        "uptake": UNKNOWN,
        "transfer": "not_assessed",
        "provenance": provenance,
        "support_dependency": dependency,
        "confidence_by_field": {"provenance": "high" if provenance == "assistant_option" else "limited"},
        "abstain_reason": "unresolved_request",
    }
    confidence = result["confidence_by_field"]
    if given_support != UNKNOWN:
        confidence["given_support"] = "high"
    if INJECTION.search(segment):
        result.update(provenance=UNKNOWN, abstain_reason="instruction_like")
        confidence["provenance"] = UNKNOWN
        return result
    if provenance in {"task_text", "teacher_template", "mixed", UNKNOWN}:
        result["abstain_reason"] = "source_uncertain"
        return result
    if re.fullmatch(r"(?:嗯+|哦+|好(?:的)?|会了|懂了|明白了|收到)[。！!\s]*", segment):
        if context.same_task and dependency == "after_hint":
            result["uptake"] = "acknowledge_only"
            confidence["uptake"] = "high"
        result.update(request_goal="none", abstain_reason="acknowledgment_only")
        return result

    labels = [label for label, pattern in LABEL_PATTERNS.items() if re.search(pattern, segment)]
    explicit = _anchored(segment) and not re.match(r"^(?:这个|这里|那它|这题|这一步)[呢吗？?，,。]", segment)
    anchor = None
    if explicit and labels:
        anchor = "user_text"
    elif context.anchor in {"original_problem", "verified_image", "current_turn_context"} and labels:
        anchor = context.anchor
    if anchor or Label.COORDINATION in labels:
        result["labels"] = labels[:3]
        confidence["labels"] = "high" if explicit or labels == [Label.COORDINATION] else "limited"
    if anchor:
        result.update(specificity="explicit" if explicit else "context_resolved", anchor_source=anchor)
        confidence["specificity"] = "high" if explicit else "limited"

    if HINT_REQUEST.search(segment):
        result.update(request_goal="hint_to_continue", requested_support="cue")
    elif re.search(r"(?:直接|只要|请给(?:我)?).{0,10}(?:答案|结果|完整解法)|帮我(?:做完|代写)", segment) and not re.search(r"不[要求给]|别给", segment):
        result.update(request_goal="answer_requested", requested_support="full_answer")
    elif ATTEMPT.search(segment) and re.search(r"帮我查|只查|哪里(?:算|写)?错|检查.{0,12}(?:对不对|是否|哪)", segment):
        result["request_goal"] = "check_attempt"
    elif Label.FACT in labels and anchor:
        result["request_goal"] = "explain_concept"
    for field in ("request_goal", "requested_support"):
        if result[field] != UNKNOWN:
            confidence[field] = "high"

    if re.search(r"我(?:原来|本来|之前)以为.+(?:但|可是|却).+", segment):
        result["mechanism"] = "gap_cued"
    elif re.search(r"你(?:刚才)?说的.+(?:是指|指的是).+吗", segment):
        result["mechanism"] = "ground_check"
    elif re.search(r"等我.{0,8}补(?:图|充)", segment):
        result["mechanism"] = "action_coordination"
    elif re.search(LABEL_PATTERNS[Label.COORDINATION], segment):
        result["mechanism"] = "attention_control"
    if result["mechanism"] != UNKNOWN:
        confidence["mechanism"] = "high"

    if provenance != "assistant_option" and not context.has_image:
        attempt = ATTEMPT.search(segment)
        basis = BASIS.search(segment)
        if attempt and basis and not re.search(r"老师|同学|助教|借用|抄|转述|原题", segment):
            result["reasoning_observed"] = [
                {"kind": "claim", "span": [offset + attempt.start(), offset + max(attempt.end(), basis.start())]},
                {"kind": "basis", "span": [offset + basis.start("basis"), offset + basis.end("basis")], "basis_source": UNKNOWN},
            ]
            confidence["reasoning_observed"] = "limited"
        ref = REFERENCE.match(segment)
        if (
            ref and context.same_task and context.elapsed is not None
            and timedelta(0) < context.elapsed <= timedelta(hours=48)
            and context.prior_qualified_turns in {1, 2}
            and ref["quote"] in context.prior_hint
            and visible_support(context.prior_hint) in {"cue", "partial_scaffold", "guided_steps"}
        ):
            step = ref["step"].strip()
            if step in context.prior_hint:
                result["uptake"] = "repeat"
                confidence["uptake"] = "high"
            # Success, independent application and transfer need stronger evidence.
            result["support_dependency"] = "after_hint"
    if result["labels"] != [Label.UNCLEAR] or result["request_goal"] not in {UNKNOWN, "none"}:
        result["abstain_reason"] = None
    elif context.has_image and context.anchor != "verified_image":
        result["abstain_reason"] = "image_unresolved"
    return result


def classify(text: str, visible_reply: str = "", *, context: Context) -> dict:
    if context.subject not in SUBJECTS or len(text) > 6000 or len(visible_reply) > 16000:
        return {"segments": [], "abstain_reason": "out_of_scope"}
    _, start = problem_parts(text)
    support = visible_support(visible_reply)
    if INJECTION.search(text) or TEMPLATE.search(text) or QUOTED.search(text):
        return {"segments": [_classify(text, 0, context, support)]}
    segments = []
    for match in re.finditer(r"[^！？!?；;。\n]+[！？!?；;。]?", text[start:]):
        segment = match.group().strip()
        if not segment:
            continue
        offset = start + match.start() + len(match.group()) - len(match.group().lstrip())
        segments.append(_classify(segment, offset, context, support))
        if len(segments) == 3:
            break
    return {"segments": segments, "abstain_reason": None if segments else "no_student_expression"}


def current_turn_action(evidence: dict) -> str:
    """Offline comparator code only. Never invoked by the chat pipeline."""
    for segment in evidence["segments"]:
        if segment["request_goal"] == "hint_to_continue":
            return "invite_own_next_step"
        if segment["request_goal"] == "check_attempt" or Label.COMPARE in segment["labels"]:
            return "ask_for_check"
        if Label.VERIFY in segment["labels"] and not segment["reasoning_observed"]:
            return "ask_for_basis"
    return "follow_current_context"
