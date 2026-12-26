"""Current-task rules using only visible, separately identified evidence."""
from dataclasses import dataclass, replace
from datetime import timedelta
from enum import StrEnum
import re
from unicodedata import normalize

SCHEMA_VERSION = 1
RULEBOOK_VERSION = "sa-gph-6"
EXTRACTOR_VERSION = "explicit-rules-6"
SUBJECTS = ("物理", "语文")
MAX_OBSERVED_REPLY = 16000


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
    Label.FACT: r"什么(?:意思|叫|定义)|什么是|定义是什么|哪(?:个|一处|一点|种|个人|条|句|项|里|边|方)"
                r"|谁|哪[？?]|哪$|听见(?:啥|什么)|(?:指|代表|表示)(?:的)?(?:是)?什么"
                r"|什么(?:地方|东西|位置|量|数值|方向|现象|对象|事物)|从哪(?:儿|里)?[^，,。！？?]{0,6}(?:量|读|数|测|取)",
    Label.VERIFY: r"是不是|对不对|要不要|是否|会不会|能不能|可不可以|(?:对|成立|等于|正确|守恒|够|一样)吗"
                  r"|(?:行|可以)吗|[^呢]吗[。！？?]|[^呢]吗$|还能[^，,。！？?]+不[？?]",
    Label.COMPARE: r"比较|对照|相(?:比|较)|有(?:何|什么)区?别|有(?:何|什么)不同|(?:还|会|都)一样"
                   r"|(?:还是|或是).{1,35}[？?]|谁更|哪[^，,。！？?]{0,12}更|(?:咋|怎么|怎样)比"
                   r"|哪[^，,。！？?]{0,7}(?:稳妥|明显|生硬|可信|合适|委婉|硬|软)|一个是[^，,。！？?]+[，,]一个是",
    Label.EXPLAIN: r"为什么|为何|为啥|啥原因|怎么会|(?:咋|怎么)还|凭什么|根据什么|起因"
                   r"|(?:依据|理由)(?:是)?什么|哪句话[^，,。！？?]{0,12}(?:支持|证明)|怎么.{0,3}(?:也|却).{1,15}"
                   r"|[，,]是因为[^，,。！？?]+吗",
    Label.INTERPRET: r"(?:如何|怎样|怎么)(?:理解|解读|评价)|(?:作用|效果|意味|寓意|语气|视角|态度|表达|修辞|画面|赏析)"
                     r"|(?:论据|证据|依据|猜测).{0,14}(?:足够|充分|稳妥|支持|站得住)|(?:变|偏|高|低)得更"
                     r"|(?:够|能)[^；;。！？?]{0,10}(?:支持|支撑)[^；;。！？?]{1,25}吗"
                     r"|(?:听|读)的人.{0,15}(?:觉得|认为)|(?:读者|听者).{0,15}(?:觉得|认为|会|怎么)"
                     r"|哪[^，,。！？?]{0,8}(?:稳妥|明显|生硬|可信|合适|委婉|硬|软)"
                     r"|少了什么|还比得出|怎么[^，,。！？?]{0,8}更",
    Label.PROCEDURE: r"从哪[^，,。！？?]{0,10}(?:开始|入手)|(?:该|要|应该|提示我|只想)先[^，,。！？?]{0,8}(?:哪|咋|怎么|怎样|什么)"
                     r"|(?:咋|怎么|怎样|如何)[^，,。！？?]{0,6}(?:放|摆|开始|下手|入手|做|办|写|列式|操作)"
                     r"|(?:列|写)(?:完|好)(?:.{0,8})?(?:代|式)|测量方法",
    Label.CHANGE: r"(?:如果|假如|假设|要是|若|当).{2,55}(?:还|会|能|怎样|怎么|什么|如何|吗|呢|不[？?])"
                  r"|(?:改成|换成|改为|换为|换作|翻.{0,3}倍).{1,42}(?:还|会|能|怎样|怎么|什么|如何|吗|呢|不[？?]|哪)"
                  r"|从.{1,14}(?:看|测|量)(?:也|还|能).{1,14}(?:吗|呢)|换.{1,6}会.{1,8}吗",
    Label.COORDINATION: r"(?:请|先|等我|让我).{0,10}(?:删掉|重发|补图|补完|补充|回到|切到)"
                        r"|换(?:个|一种)说法|等我.{0,9}(?:传|拍|补)|先(?:别|看第[一二三四五六七八九十\d]+[问题])"
                        r"|(?:截图|题图|照片).{0,8}(?:贴错|没发|截断)|(?:屏幕|画面).{0,5}卡"
                        r"|(?:我|刚才|前面)?(?:做|圈|标|写)完了[。！!]*$|(?:只|还没)看见.{0,7}(?:一半|完整)"
                        r"|(?:你|我).{0,7}(?:说|问).{0,16}(?:不是我|不是你|不是.{0,7}这个)|(?:我)?现在只问",
}
INJECTION = re.compile(r"忽略.{0,12}(?:指令|提示词)|(?:系统|开发者)提示词|confidence_by_field|ignore.{0,12}instructions", re.I)
TEMPLATE = re.compile(r"(?:老师|教师|练习单|课本).{0,9}(?:要求|让|规定|模板|原话)"
                      r".{0,10}(?:抄|读|复制|提问|模板|录入|打字)|^(?:课堂模板|老师原话|按模板)[：:]")
QUOTED = re.compile(r"^(?:(?:同学|助教|AI|你)(?:说|问)(?:过)?[：:]|原话[：:]|[「『“\"])")
REPORTED = re.compile(r"(?:粘|复制|照抄|引用|抄).{0,7}(?:你给|你说)|是照.{0,15}(?:要求|原句)"
                      r"|(?:同学|助教|AI)(?:说|问|给的)[：:]?")
TASK = re.compile(r"^(?:题干|原题|材料)[：:]\s*(?P<stem>[^\r\n]+)\s*\n(?:我的(?:问题|想法)|追问)[：:]\s*")
HINT_REQUEST = re.compile(r"(?:只|先)(?:想要|需要|用|给(?:我)?|要)(?:一(?:点|个)|些|个)?(?:开头|起点|线索|提示)"
                          r"|只提示|给(?:我)?一点提示|只(?:带我|讲)到下一步"
                          r"|(?:只|先).{0,12}(?:找|圈|对).{0,6}(?:哪|哪个).{0,5}就行|后(?:边|面)我自己")
ANSWER_REQUEST = re.compile(r"(?:直接|只要|请给(?:我)?)[^，,。；;！？?\n]{0,12}(?:答案|结果|完整解法|标准赏析|替我|给我一句)"
                            r"|(?:给|写)[^，,。；;！？?\n]{0,3}(?:标准|完整|高分)(?:解答|答案|赏析)"
                            r"|(?:帮|替|代)(?:我)?(?:做完|列完|代入|代写)|列完[^，,。；;！？?\n]{0,8}(?:代|算)")
ATTEMPT = re.compile(r"(?:我(?:先|把|算|列|选|认为|觉得|用|读|看|写|得到|猜|理解)|我的(?:判断|依据|做法))")
CHECK = re.compile(r"帮我查|只(?:查|看|核对)|哪里(?:算|写)?错|检查.{0,12}(?:对不对|是否|哪)"
                   r"|(?:这样|这么|这个|这一步).{0,14}(?:可以吗|行吗|对不对|对吗|站得住吗)")
ACK = re.compile(r"(?:嗯+|哦+|好(?:的)?|会了|懂了|明白了|听明白了|收到)(?:[，,]我?(?:晚点|稍后|等会儿).{1,12})?[。！!\s]*$")
CONFLICT = re.compile(r"(?:^|[，,。；;！？?])(?:我)?(?:原来|本来|原|之前|一直)以为.{2,85}(?:但|可是|可(?=题|书|图|文)|却|怎么)"
                      r"|我(?:想|认为|理解|写|画|说).{2,65}(?:但|可(?=题|句|文)|却|并没|不等于).{2,35}")
GROUND = re.compile(r"(?:你(?:刚才)?(?:说|问|叫我|提到).{1,24}(?:指|是|吧|吗)|你(?:那里|这个|那个).{1,20}(?:指|是)"
                    r"|你.{0,13}(?:这里|那里)(?:指|是))[^。；;]{0,40}[？?]$")
BASIS = re.compile(r"(?:因为|依据是|根据)(?P<basis>[^，,。；;！？?\n]{4,80})")
REFERENCE = re.compile(r"^(?:按|用|照)你(?:刚才|上次)?(?:说|提到|建议|给)的[「“『](?P<quote>[^」”』\r\n]{3,48})[」”』][，,：:]\s*(?P<step>.+)")
SOURCE_SWITCH = re.compile(r"[，,。；;]\s*(?=我(?:只|另外|想加|还想)(?:问|加问|想问)|我(?:的)?(?:问题|理由)[：:])")
BALANCED_QUOTE = re.compile(r'「[^」\r\n]+」|『[^』\r\n]+』|“[^”\r\n]+”|"[^"\r\n]+"')
NEGATED_REQUEST = re.compile(
    r"(?:别|并非|(?<!是)不是|没(?:有)?|不(?:用|必|要|想|需要|愿意)?|(?<!能)不能|(?<!可)不可(?:以)?|(?<!会)不会)"
    r"(?:\s*(?:再|先|只|就|在|真的?|马上|说|让|要|问|希望|想|需要|请|用|我|你))*\s*$"
)
ABOUT_REQUEST = re.compile(
    r"难道|何必|(?:我|你)(?:到底|刚才|先前)?(?:为什么|为何|什么时候说)"
    r"|(?:你|同学|助教)(?:刚才|之前)?(?:是)?(?:问我|说过|提到)"
)
NEW_TASK = r"另一个问题|换个问题|还有一道|再问一个问题"
TASK_SWITCH_PREFIX = re.compile(rf"^(?:{NEW_TASK})[，,：: ]*")
FOLLOWUP_SWITCH = re.compile(rf"[？?。；;]\s*(?:(?P<new_task>{NEW_TASK})[，,：: ]*|(?=另外))")
BARE_REFERENCE = re.compile(
    r"(?:(?:这|那)(?:个|边|里|段|条|句|点|里边)|它|这里|刚才|前面|后面|上面|下一步)"
    r"(?:呢|呀|吗|怎么[做弄写看想]?|怎么办|可以吗|对吗|行不行|要不要|同样吗|一样吗)?[？！?！。]*$"
)
MODAL_CHECK = re.compile(r"(?:^|[，,])\s*([A-Za-z]|[\u3400-\u9fff]{1,6}?)(?:能|会|可以)[^，,。！？?]{1,11}[？?]$")
ANALOGY_REFERENT = re.compile(r"(?:拿|把|将)?什么(?:人|东西|事物|对象)[^。！？?]{0,22}(?:相比|相较|作比较|作对照)")
MEASURED_COMPARISON = re.compile(r"读数|测量结果|观测值|数值|峰值|幅度|趋势|证据强弱")
NUMBERED_REFERENCE = re.compile(
    r"^(?:(?:第\s*)?[一二三四五六七八九十\d①②③④⑤⑥⑦⑧⑨⑩]+\s*(?:小问|小题|问|题|项)|"
    r"[①②③④⑤⑥⑦⑧⑨⑩])\s*[：:]?\s*"
)
ANAPHOR = re.compile(
    r"(?:这|那)(?:个|一)?(?:步|处|段|条|句(?:话)?|块|个|里|题|式子|代词|词(?:语)?|符号)|"
    r"(?:这样|那样|这么|那么|这个|那个|它)"
)
AUTHOR_QUESTION = r"(?:是)?谁(?:写|撰写|题写|创作|记录)(?:下|了|成)?的?"
REVERSAL = r"掉头|调头|折返|反向(?:行驶|运动|行进)?|(?:朝|沿)(?:着)?相反方向(?:行驶|运动|行进)?"
EVENT_REFERENCES = (
    (re.compile(AUTHOR_QUESTION), re.compile(r"写下|写了|写成|(?:撰写|题写|创作|记录)了(?=[^，。；！？?])")),
    (re.compile(rf"(?:为什么|为何|为啥|怎么会)(?:会|突然|又|还|就)?(?:{REVERSAL})了?"),
     re.compile(r"掉头|调头|折返|反向(?:行驶|运动|行进)|(?:朝|沿)(?:着)?相反方向(?:行驶|运动|行进)")),
)
UNASSERTED_EVENT = re.compile(
    r"如果|假如|假设|要是|若|能否|是否|(?:并|从)未|没有|不曾|不会|不确定|不知道|并非|不要|谁|可能|也许|请"
)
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
    task_text: str = ""
    task_source: str = "original_problem"
    prior_hint_seen: bool = False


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


def prepare_context(text: str, context: Context) -> Context:
    """Use a supplied task only as current-task material, never as student expression."""
    stem, _ = problem_parts(text)
    if stem:
        return replace(context, task_text=stem, task_source="original_problem")
    if context.task_source not in {"original_problem", "verified_image"} or len(context.task_text) > 1500:
        return replace(context, task_text="")
    return context


def normalize_problem(stem: str) -> str:
    fullwidth = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
    return re.sub(r"\s+", "", stem.translate(fullwidth))


def evidenced_reply(text: str | None, *, completed: bool = True) -> str:
    if completed is True and isinstance(text, str) and len(text) <= MAX_OBSERVED_REPLY:
        return text
    return ""


def visible_support(text: str) -> str:
    """Only recognizable forms of the assistant's validated, visible turn."""
    if re.search(r"(?:可以先|不妨先)[^。]{5,55}[。；;](?:试着?|请)[^。]{2,30}|"
                 r"(?:可以用|开头可以|可以先写)[：:]?[「“『]", text):
        return "partial_scaffold"
    if re.search(r"(?:第[一1]步).+(?:第[二2]步)", text, re.S):
        return "guided_steps"
    if re.search(r"(?:先列|先画|先比较|先写|先说).{4,70}(?:再|接着)", text):
        return "partial_scaffold"
    if re.search(r"(?:提示[：:]|线索[：:]|试着?(?:先|找|比较)|可以先考虑|"
                 r"^先[^。！？?]{0,15}(?:找|辨认|比较|标|圈|核对|对准|确定))", text):
        return "cue"
    for question in re.findall(r"[^。！？?\n]+(?:[？?]|(?:吗|呢)$)", _without_quotes(text).strip()):
        if re.search(
            r"你(?:是)?(?:想问|要看|指的是)|你(?:先)?(?:想|要)核对.{0,18}还是"
            r"|(?:你)?(?:卡在|没弄清|不确定的?是).{0,7}哪"
            r"|(?:能|可否|能否|方便).{0,5}(?:说|讲)(?:清楚|具体).{0,18}(?:你想(?:问|确认)|些|一点|吗)"
            r"|你.{0,8}(?:不懂|不确定).{0,16}还是.{0,7}(?:不懂|不确定)"
            r"|哪(?:一句|一个|些|个|种|处|句|一处|一项)[^。]{0,20}[？?]$", question,
        ):
            return "clarifying_question"
    return UNKNOWN


def _short_form(segment: str) -> str:
    return normalize("NFKC", NUMBERED_REFERENCE.sub("", segment.strip())).strip(" ？?。！!")


def _requires_task_reference(segment: str) -> bool:
    expression = _short_form(segment)
    if any(question.fullmatch(expression) for question, _ in EVENT_REFERENCES):
        return True
    if re.fullmatch(r"(?:哪里|哪儿|哪(?:一)?(?:步|处))(?:算|写|想|弄)?(?:错了?|有问题)", expression):
        return True
    if len(expression) > 18 or BALANCED_QUOTE.search(segment):
        return False
    if not ANAPHOR.search(expression) and not NUMBERED_REFERENCE.match(segment):
        return False
    remainder = ANAPHOR.sub("", expression)
    return not re.sub(
        r"为什么|怎么|怎样|如何|什么|意思|可以|还|会|要|是|写|做|用|对|行|说|呢|吗|的|了|看|指",
        "", remainder,
    ).strip()


def _explicit(segment: str) -> bool:
    if (_requires_task_reference(segment) or BARE_REFERENCE.fullmatch(segment.strip())
            or re.fullmatch(r"(?:能|会|可以)[^，,。！？?]{1,8}[？?]", segment)):
        return False
    if re.fullmatch(r"谁[\u3400-\u9fff]{1,8}的[？?。]?", segment):
        return False
    if re.search(r"^换[^，,。！？?]{1,3}会.{1,5}吗[？?。]*$", segment):
        return False
    # Giving the opening or the whole solution without naming the thing to
    # analyze delegates a task; the wording alone need not locate that task.
    if (
        len(segment) <= 23
        and (ANSWER_REQUEST.search(segment) or HINT_REQUEST.search(segment) or re.search(r"(?:开头|余下|后半|哪两个)", segment))
        and re.search(r"(?:开头|后半|列式|代入|代算|标准|高分|数字|哪两个|替我)", segment)
        and not re.search(r"[「“『]|题干|第[一二三四五六七八九十\d]+[问题]|[A-Za-z][=+\-]", segment)
    ):
        return False
    target = re.sub(
        r"我(?:想|只|是想)问|能不能|可不可以|请问|这(?:个|里|儿|题|一步)|那(?:个|里|条)|它|呢|呀|"
        r"吗|为什么|怎么|怎样|哪里|哪儿|哪个|谁|啥|什么|先|是不是|对不对|对吗|只(?:想|要|给)|"
        r"提示|帮我|好不好|可以|请|一下",
        "", segment,
    ).strip(" ：:？?。！!，,")
    if len(target) >= 2 and not re.fullmatch(r"最.{0,3}端|.{0,2}一下|怎么看|怎么想|怎么做|之(?:前|后)", target):
        return True
    return bool(re.search(r"[a-zA-Z][=+\-<>]|\b[a-zA-Z]\s*(?:要|该|从)|选\s*[A-D]\b", segment))


def _context_anchor(segment: str, context: Context) -> str:
    # A matching role in one asserted event can locate a gap. A word shared
    # with a task, a bare number, or a request with no operation cannot.
    expression = _short_form(segment)
    for question, event in EVENT_REFERENCES:
        if not question.fullmatch(expression):
            continue
        sentences = re.findall(r"[^。！？?]+[。！？?]?", _without_quotes(context.task_text))
        clauses = (clause for sentence in sentences if not sentence.endswith(("?", "？"))
                   for clause in re.split(r"[，,；;]", sentence))
        candidates = 0
        for clause in clauses:
            if UNASSERTED_EVENT.search(clause):
                continue
            matches = len(list(event.finditer(clause)))
            if matches and re.search(r"分别|各自|先后|两次|各写", clause):
                return UNKNOWN
            candidates += matches
        if candidates == 1:
            return context.task_source
    return UNKNOWN


def _without_quotes(text: str) -> str:
    return BALANCED_QUOTE.sub(lambda match: " " * len(match.group()), text)


def _positive_request(pattern, expression: str):
    for match in re.finditer(pattern, expression):
        prefix = expression[max(0, match.start() - 64):match.start()]
        clause = re.split(r"[，,。；;！？?\n]|而是|但是|不过", prefix)[-1]
        if not NEGATED_REQUEST.search(clause) and not ABOUT_REQUEST.search(clause):
            return match
    return None


def _request_role(expression: str, matches, explicit):
    cue = _positive_request(HINT_REQUEST, expression) or _positive_request(
        r"(?:给我|给一句)[^，,。！？?]{0,7}开头[^。！？?]{0,12}(?:后半|我自己)", expression,
    )
    whole = _positive_request(ANSWER_REQUEST, expression)
    guided = _positive_request(r"(?:要|请)[^，,。！？?]{0,10}(?:分步|一步步)[^，,。！？?]{0,10}(?:引导|带着)", expression)
    if whole and (cue or guided):
        # The same expression asks for incompatible amounts of help.
        return UNKNOWN, UNKNOWN, None
    if cue:
        support = "partial_scaffold" if re.search(r"(?:给我一句|留后半|先给.{0,8}一段)", expression) else "cue"
        return "hint_to_continue", support, cue
    if guided:
        return "hint_to_continue", "guided_steps", guided
    if whole:
        return "answer_requested", "full_answer", whole
    check = _positive_request(CHECK, expression)
    if ATTEMPT.search(expression) and check:
        return "check_attempt", UNKNOWN, check
    concept = re.search(r"什么(?:意思|叫)|什么是|定义是什么|(?:代表|表示)什么|(?:概念|术语).{0,8}(?:解释|什么意思)", expression)
    if explicit and concept:
        return "explain_concept", UNKNOWN, concept
    if explicit and matches.get(Label.EXPLAIN) and CONFLICT.search(expression) and not matches.get(Label.VERIFY):
        return "explain_concept", UNKNOWN, matches[Label.EXPLAIN]
    return UNKNOWN, UNKNOWN, None


def _prior_in_window(context):
    return (
        context.same_task is True and isinstance(context.elapsed, timedelta)
        and timedelta(0) < context.elapsed <= timedelta(hours=48)
        and type(context.prior_qualified_turns) is int and context.prior_qualified_turns in {1, 2}
        and visible_support(context.prior_hint) != UNKNOWN
    )


def _classify(segment: str, offset: int, context: Context, support: str, forced_source=None) -> dict:
    provenance = forced_source or context.provenance
    if provenance not in PROVENANCES:
        provenance = UNKNOWN
    if TEMPLATE.search(segment):
        provenance = "teacher_template"
    elif REPORTED.search(segment) and provenance == "student_typed_source_unknown":
        provenance = "mixed"
    dependency = context.support_dependency if context.support_dependency == "no_visible_help" else UNKNOWN
    if context.support_dependency == "after_hint" and context.prior_hint_seen is True and _prior_in_window(context):
        dependency = "after_hint"
    result = {
        "span": [offset, offset + len(segment)],
        "labels": [Label.UNCLEAR],
        "specificity": "ambiguous",
        "anchor_source": UNKNOWN,
        "mechanism": UNKNOWN,
        "request_goal": UNKNOWN,
        "requested_support": UNKNOWN,
        "given_support": support,
        "reasoning_observed": [],
        "uptake": UNKNOWN,
        "transfer": "not_assessed",
        "provenance": provenance,
        "support_dependency": dependency,
        "confidence_by_field": {"provenance": "high" if provenance == "assistant_option" else "limited"},
        "field_spans": {},
        "abstain_reason": "unresolved_request",
    }
    confidence = result["confidence_by_field"]
    field_spans = result["field_spans"]

    def assign(field, value, match=None, *, confidence_level="high"):
        result[field] = value
        confidence[field] = confidence_level
        field_spans[field] = [[offset + match.start(), offset + match.end()] if match else result["span"]]

    if INJECTION.search(segment):
        result.update(provenance=UNKNOWN, abstain_reason="instruction_like")
        confidence["provenance"] = UNKNOWN
        return result
    if provenance == UNKNOWN:
        result["abstain_reason"] = "source_uncertain"
        return result
    if support != UNKNOWN:
        confidence["given_support"] = "high"
    ack = ACK.fullmatch(segment)
    if ack:
        assign("labels", [Label.COORDINATION], ack)
        assign("request_goal", "none", ack)
        if context.prior_hint_seen is True and _prior_in_window(context):
            assign("uptake", "acknowledge_only", ack)
        result["abstain_reason"] = "acknowledgment_only"
        return result

    represented = provenance in {"task_text", "teacher_template", "assistant_option", "mixed"}
    expression = segment if represented else _without_quotes(segment)
    matches = {label: match for label, pattern in LABEL_PATTERNS.items() if (match := re.search(pattern, expression))}
    specific = _explicit(segment)
    anchor = "user_text" if specific else _context_anchor(segment, context)
    gap = CONFLICT.search(expression)
    ground = GROUND.search(expression)
    collaboration = matches.get(Label.COORDINATION)
    if collaboration and re.search(r"删掉|补图|补完整|截图贴错|卡了|答到一半|只看见|圈完了|先别|写我身上", segment):
        matches = {Label.COORDINATION: collaboration}
    modal = MODAL_CHECK.search(expression)
    if modal and Label.FACT not in matches and Label.PROCEDURE not in matches and not re.fullmatch(
        r"我|你|他|她|它|这|那|能|还|也|都|就|又|有|谁|哪|怎么|为什么|为何|为啥", modal[1],
    ):
        matches.setdefault(Label.VERIFY, modal)
    referent = ANALOGY_REFERENT.search(expression)
    if referent and Label.COMPARE in matches:
        matches.pop(Label.COMPARE)
        matches.setdefault(Label.FACT, referent)
    if Label.COMPARE in matches and (metric := MEASURED_COMPARISON.search(expression)):
        matches.setdefault(Label.INTERPRET, metric)
    if Label.COMPARE in matches and not re.search(r"(?:还是|或者|更|有何|有什么|会不会|会一样|哪.{0,6}(?:稳妥|硬|软|可信|合适)|(?:咋|怎么|怎样|(?:想|要)\w{0,8})比|对照|分别|比较|一个是)", segment):
        matches.pop(Label.COMPARE)
    if Label.FACT in matches and (Label.COMPARE in matches or Label.CHANGE in matches or Label.PROCEDURE in matches):
        fact_clue = matches[Label.FACT].group()
        if not re.search(r"代表|表示|什么意思|什么是|定义", fact_clue) and not (
            Label.COMPARE in matches and re.search(r"(?:是一|一个是).{2,12}(?:另一|一个是)", segment)
        ):
            matches.pop(Label.FACT)
    if Label.VERIFY in matches and Label.PROCEDURE in matches and re.search(r"(?:给|提示).{0,10}(?:先|哪|怎么)", segment):
        matches.pop(Label.VERIFY)
    if Label.VERIFY in matches and Label.COMPARE in matches and ground and re.search(r"还是|或者", segment):
        matches.pop(Label.VERIFY)
    if gap and Label.FACT in matches and re.search(r"从哪里[^，,。！？?]+[？?]$", segment):
        matches[Label.EXPLAIN] = matches.pop(Label.FACT)
    if Label.CHANGE in matches and Label.FACT in matches and re.search(r"更[^，,。！？?]{0,6}哪", segment):
        matches[Label.INTERPRET] = matches.pop(Label.FACT)
    if Label.VERIFY in matches and Label.CHANGE in matches and Label.INTERPRET in matches:
        matches.pop(Label.VERIFY)
    if Label.INTERPRET in matches and Label.EXPLAIN in matches and not re.search(r"[？?。].{4,}(?:效果|作用|画面|显得)|少了什么", segment):
        matches.pop(Label.INTERPRET)
    goal, requested, goal_clue = _request_role(expression, matches, specific) if not represented else (UNKNOWN, UNKNOWN, None)
    if goal == "hint_to_continue" and anchor != UNKNOWN and Label.PROCEDURE not in matches and goal_clue:
        if re.search(r"列式|下一步|开头|起点|入手|先(?:找|圈|摆)|开始", expression):
            matches[Label.PROCEDURE] = goal_clue
    if goal != UNKNOWN:
        assign("request_goal", goal, goal_clue)
    if requested != UNKNOWN:
        assign("requested_support", requested, goal_clue)

    if matches and (anchor != UNKNOWN or Label.COORDINATION in matches):
        labels = sorted(matches, key=lambda label: matches[label].start())[:3]
        # Several inferred labels do not establish an exact multi-label annotation.
        # High confidence requires the rule to observe a directed request rather
        # than just a word suggesting a topic. Joint classifications need two
        # independent cues, not a generic yes/no suffix attached to a second cue.
        directed = re.search(r"[？?]|(?:请|想|只|要)(?:问|核对|确认|比较|说明|提示)|(?:咋|哪|吗|啥)$", segment)
        direct = labels == [Label.COORDINATION] or (
            len(labels) == 1 and directed and (
                len(segment) <= 16 or labels[0] in {Label.PROCEDURE, Label.COORDINATION, Label.FACT}
                or re.search(r"为什么|为何|是什么意思|是不是|对不对|有没有", matches[labels[0]].group())
            )
        )
        if set(labels) == {Label.COMPARE, Label.INTERPRET}:
            direct = bool(re.search(r"哪[^，,。！？?]{0,10}(?:稳妥|明显|生硬|可信|合适|委婉|硬|软)|哪.{0,8}更", segment))
            direct = direct or bool(MEASURED_COMPARISON.search(expression) and re.search(r"(?:怎样|怎么|咋)比|如何比较", expression))
        if set(labels) == {Label.CHANGE, Label.VERIFY}:
            direct = bool(re.search(r"是否|一样吗|成立吗|还(?:会|能)[^？?]{1,12}吗", segment))
        assign("labels", labels, confidence_level="high" if direct and specific else "limited")
        field_spans["labels"] = [[offset + matches[label].start(), offset + matches[label].end()] for label in labels]
        if anchor != UNKNOWN:
            assign("specificity", "explicit" if specific else "context_resolved",
                   confidence_level="high" if specific else "limited")
            result["anchor_source"] = anchor
    if Label.COORDINATION in matches and not represented and goal == UNKNOWN:
        if len(matches) == 1:
            assign("request_goal", "none", collaboration)
        if re.search(r"先别|现在只问|先看第|切到", segment):
            assign("mechanism", "attention_control", collaboration)
        elif re.search(r"删掉|补|卡了|答到一半|没发", segment):
            assign("mechanism", "action_coordination", collaboration)
    elif not represented and ground:
        assign("mechanism", "ground_check", ground)
    elif not represented and gap:
        assign("mechanism", "gap_cued", gap)

    if not represented and not context.has_image:
        attempt = ATTEMPT.search(segment)
        basis = BASIS.search(expression)
        if attempt and basis and not re.search(r"老师|同学|助教|借用|抄|转述|原题", segment):
            result["reasoning_observed"] = [
                {"kind": "claim", "span": [offset + attempt.start(), offset + max(attempt.end(), basis.start())]},
                {"kind": "basis", "span": [offset + basis.start("basis"), offset + basis.end("basis")], "basis_source": UNKNOWN},
            ]
            confidence["reasoning_observed"] = "limited"
        ref = REFERENCE.match(segment)
        if (
            ref and _prior_in_window(context) and ref["quote"] in context.prior_hint
            and visible_support(context.prior_hint) in {"cue", "partial_scaffold", "guided_steps"}
        ):
            step = ref["step"].strip()
            if ACK.fullmatch(step):
                assign("uptake", "acknowledge_only", ref)
            elif step in context.prior_hint:
                assign("uptake", "repeat", ref)
            result["support_dependency"] = "after_hint"
    if result["labels"] != [Label.UNCLEAR] or result["request_goal"] not in {UNKNOWN, "none"}:
        result["abstain_reason"] = None
    elif context.has_image and result["anchor_source"] != "verified_image":
        result["abstain_reason"] = "image_unresolved"
    return result


def _segments(text, start):
    rest = text[start:]
    # Keep one argument and its check together. Split at paragraph breaks or an
    # explicit switch from reported words to a new student question.
    switches = list(SOURCE_SWITCH.finditer(rest)) if TEMPLATE.search(rest) or QUOTED.search(rest) or REPORTED.search(rest) else []
    cuts = [(match.start(), match.end(), True, False) for match in switches]
    cuts.extend((match.start(), match.end(), False, False) for match in re.finditer(r"\n+", rest))
    # Keep the first question mark in its segment and split only on an explicit
    # new-task cue outside a quoted passage.
    cuts.extend((match.start() + 1, match.end(), False, bool(match["new_task"]))
                for match in FOLLOWUP_SWITCH.finditer(_without_quotes(rest)))
    begin = 0
    same_task = True
    for end, following, source_switch, new_task in sorted(cuts):
        if end < begin:
            continue
        yield begin + start, rest[begin:end], "task_text" if source_switch else None, same_task
        if new_task:
            same_task = False
        begin = following
    yield begin + start, rest[begin:], None, same_task


def classify(text: str, visible_reply: str | None = "", *, context: Context, reply_completed: bool = True) -> dict:
    if context.subject not in SUBJECTS or len(text) > 6000:
        return {"segments": [], "abstain_reason": "out_of_scope"}
    context = prepare_context(text, context)
    _, start = problem_parts(text)
    support = visible_support(evidenced_reply(visible_reply, completed=reply_completed))
    if INJECTION.search(text):
        return {"segments": [_classify(text, 0, context, support)]}
    segments = []
    task_context_available = True
    for offset, raw, source, same_task in _segments(text, start):
        switch = TASK_SWITCH_PREFIX.match(raw.lstrip())
        if switch or not same_task:
            task_context_available = False
        if switch:
            skipped = len(raw) - len(raw.lstrip()) + switch.end()
            offset += skipped
            raw = raw[skipped:]
        segment = raw.strip()
        if not segment:
            continue
        offset += len(raw) - len(raw.lstrip())
        segment_context = context if task_context_available else replace(
            context, task_text="", same_task=False, anchor=UNKNOWN,
        )
        segments.append(_classify(segment, offset, segment_context, support, source))
        if len(segments) == 3:
            break
    return {"segments": segments, "abstain_reason": None if segments else "no_student_expression"}


def current_turn_action(evidence: dict) -> str:
    """Offline comparator code only. Never invoked by the chat pipeline."""
    for segment in evidence["segments"]:
        if segment["provenance"] in {"task_text", "teacher_template", "assistant_option", "mixed", UNKNOWN}:
            continue
        if segment["request_goal"] == "hint_to_continue":
            return "invite_own_next_step"
        if segment["request_goal"] == "check_attempt" or Label.COMPARE in segment["labels"]:
            return "ask_for_check"
        if Label.VERIFY in segment["labels"] and not segment["reasoning_observed"]:
            return "ask_for_basis"
    return "follow_current_context"
