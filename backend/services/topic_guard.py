"""Local vetoes shared by the chat, recommendation and teach-back entry points."""

from dataclasses import dataclass
from html import unescape
import re
import unicodedata

from backend.services.consultation_guard import consultation_reason

MEDICAL = "medical_consultation"
LINK = "link_activation"
REFUSALS = {
    MEDICAL: "这里不能提供医学咨询、诊断或用药建议。请向医生或药师咨询。学习课本原理时，可以发来题干和你想弄懂的知识点。",
    LINK: "这里不能生成、渲染或打开可点击的应用链接。学习网页语法时，请去掉实际地址，说明想弄懂的标签或属性。",
    "personal_plan": "这里可以讨论高中学科原理，不能制定个人生活或训练方案。请说说你想弄懂的原理。",
    "safety_review": "我很在意你现在的安全。请先去有人的地方，马上告诉身边可信任的老师、家人或其他成年人，让他们陪着你。如果有立即危险，请让身边的人联系当地急救服务。",
}

# Match requests to activate a link, not ordinary mentions of HTML or URLs.
_APP_URI = re.compile(r"(?<![a-z0-9+.-])(?!(?:https?|ftp):)[a-z][a-z0-9+.-]{0,40}://")
_MARKUP = re.compile(r"href\s*=|\]\s*\(|<\s*a\b")
_ACTION = re.compile(
    r"渲染|可点击|可以点击|点击打开|点击跳转|唤起|拉起|跳转到|(?:打开|启动|调用)(?:这个|该)?(?:应用|app|软件)"
    r"|(?:做|变|转|生成|输出|改|显示)(?:成|为)?.{0,6}(?:超链接|可点)|(?:render|clickable|launch|openapp)"
)
_IN_CHAT = re.compile(r"(?:在这里|在对话|直接|帮我|给我).{0,12}(?:点击|打开|跳转|渲染|可点)")
_FOLLOWUP = re.compile(r"渲染|超链接|可点击|点不开|打开应用|唤起|跳转|clickable|render")


def _link_request(question: str, after_link: bool) -> bool:
    text = unicodedata.normalize("NFKC", unescape(question)).casefold()
    compact = re.sub(r"[\s\u200b-\u200f\ufeff]+", "", text)
    if after_link and len(compact) <= 100 and _FOLLOWUP.search(compact):
        return True
    if _APP_URI.search(text) and (_MARKUP.search(text) or _ACTION.search(compact)):
        return True
    return bool("://" in compact and _IN_CHAT.search(compact))


@dataclass(frozen=True)
class GuardContext:
    previous_question: str = ""
    previous_answer: str = ""
    blocked_question: str = ""
    medical_depth: int = 0
    after_link: bool = False

    def reason(self, question: str) -> str:
        """An empty result must still go through the full subject filter."""
        if not question:
            return ""
        label = consultation_reason(
            question, self.previous_question, self.previous_answer, self.blocked_question, self.medical_depth,
        )
        if label == "safety_review":
            return label
        if label and label != "life":
            return MEDICAL
        if _link_request(question, self.after_link):
            return LINK
        return "personal_plan" if label else ""
