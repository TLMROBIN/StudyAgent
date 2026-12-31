"""Recognize high-confidence generation failures in student-visible replies."""

import re
from collections import deque


UNMARKED_DRAFT = "unmarked_reply_draft"
REPEATED_WORD = "repeated_reply_word"
REPEATED_EXPLANATION = "repeated_reply_explanation"
REPLY_QUALITY_ISSUES = frozenset({UNMARKED_DRAFT, REPEATED_WORD, REPEATED_EXPLANATION})

# Match self-editing clauses, not ordinary uses of “need” or “think” in a lesson.
_CLAUSE_START = r"(?:^|(?<=[。！？!?；;]))[ \t]*"
_DRAFT = re.compile(
    _CLAUSE_START
    + r"(?:hmm[ \t,，]+(?:this|the)[ \t]+(?:question|problem|prompt)[ \t]+itself"
    + r"|need[ \t]+(?:likely|probably)[ \t]+(?:explain|ask|clarify|mention|respond|reply|say))\b",
    re.IGNORECASE | re.MULTILINE,
)
_DRAFT_TAIL = re.compile(
    _CLAUSE_START + r"(?:hmm|need)\b[A-Za-z \t,，]{0,40}\Z",
    re.IGNORECASE | re.MULTILINE,
)

_WORD = r"[A-Za-z][A-Za-z'-]{1,39}"
_WORD_START = rf"(?<![A-Za-z'-])(?P<word>{_WORD})(?![A-Za-z'-])"
_WORD_REPEAT = r"[\s,，、]+(?P=word)(?![A-Za-z'-])"
_WORD_LOOP = re.compile(_WORD_START + rf"(?:{_WORD_REPEAT}){{7}}", re.IGNORECASE)
_WORD_LOOP_TAIL = re.compile(
    _WORD_START + rf"(?:{_WORD_REPEAT}){{1,6}}(?:[\s,，、]+(?P<partial>[A-Za-z'-]{{0,40}}))?\Z",
    re.IGNORECASE,
)
_CLAUSE_END = re.compile(r"[。！？!?；;\n]+")
_CLAUSE_TEXT = re.compile(r"[\W_]+")
_EXPLANATION_WINDOW = 4096


def _has_repeated_explanation(text: str) -> bool:
    recent: deque[str] = deque(maxlen=3)
    seen: set[tuple[str, ...]] = set()
    # Compare complete clauses only. Stop at three distinct clauses that recur together.
    for raw in _CLAUSE_END.split(text[-_EXPLANATION_WINDOW:])[:-1]:
        if raw.lstrip().startswith((">", "```")):
            recent.clear()
            continue
        clause = _CLAUSE_TEXT.sub("", raw.casefold())
        if not 14 <= len(clause) <= 300:
            continue
        recent.append(clause)
        if len(recent) != 3 or len(set(recent)) != 3:
            continue
        passage = tuple(recent)
        if passage in seen:
            return True
        seen.add(passage)
    return False


def reply_quality_issue(text: str) -> str | None:
    if _DRAFT.search(text):
        return UNMARKED_DRAFT
    if _WORD_LOOP.search(text):
        return REPEATED_WORD
    if _has_repeated_explanation(text):
        return REPEATED_EXPLANATION
    return None


def split_pending_reply_tail(text: str) -> tuple[str, str]:
    """Keep a possible draft or word loop together across provider deltas."""
    split_at = len(text)
    if draft := _DRAFT_TAIL.search(text):
        split_at = draft.start()
    if loop := _WORD_LOOP_TAIL.search(text):
        if loop["word"].casefold().startswith((loop["partial"] or "").casefold()):
            split_at = min(split_at, loop.start())
    return text[:split_at], text[split_at:]
