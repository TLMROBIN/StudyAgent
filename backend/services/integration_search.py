"""Physics-only dispatch and public indexes. No student text goes to peers."""

import asyncio
import json
import logging
import math
import re
import unicodedata
from pathlib import Path

from sqlalchemy import select

from backend.database import SessionLocal
from backend.models.conversation import Message, MessageRole
from backend.models.integration import execute, immediate, one
from backend.services import integration_protocol as wire
from backend.services.filter_service import filter_service
from backend.services.integration_protocol import (
    enabled,
    env,
    flag,
    jcs,
    parse,
    require,
    sha,
    validate,
)
from backend.services.integration_service import (
    checked_context,
    context_row,
    conversation,
    unsafe,
)
from backend.services.vector_store_service import vector_store_service

MANIFEST = (Path(__file__).parents[1] / "data/pep2019_knowledge.json").read_bytes()
NODES = {n["stable_code"]: n for n in json.loads(MANIFEST)["records"]}
if set(NODES) != set(wire.DEFS["Code"]["enum"]) or len(NODES) != 158:
    raise RuntimeError("Unexpected physics ontology")
BY_ID = {n["id"]: n for n in NODES.values()}
SIDES = {
    "questions": ("hsp", "hsp_physics_questions", "QUESTION_MIN_COSINE"),
    "animations": ("edusimu", "edusimu_physics_animations", "ANIMATION_MIN_COSINE"),
}
COLLECTIONS = {}
logger = logging.getLogger(__name__)


def chapter(code):
    node = NODES[code]
    if node["level"] == 3:
        node = BY_ID[node["parent_id"]]
    return node["stable_code"] if node["level"] == 2 else None


def normalize(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def entities(node):
    if node["level"] == 1:
        return set()
    name = re.sub(r"^(第.+?章\s*|实验：)", "", node["name"])
    values = {name, *node["aliases"], *re.split(r"[ 、与和]|——", name)}
    for term in (
        "安培力",
        "洛伦兹力",
        "平抛运动",
        "万有引力",
        "双缝干涉",
        "电动势",
        "欧姆定律",
        "机械能守恒",
        "动量守恒",
        "能量守恒",
        "速度",
        "加速度",
        "电场强度",
        "电容器",
        "电阻率",
        "磁通量",
        "内阻",
        "牛顿第二定律",
    ):
        if (
            term in name
            or (term == "安培力" and "通电导线的作用力" in name)
            or (term == "洛伦兹力" and "运动电荷的作用力" in name)
        ):
            values.add(term)
    return {normalize(x) for x in values if 2 <= len(normalize(x)) <= 48} - {
        "实验",
        "问题",
        "物理",
        "应用",
        "时间",
        "位置",
        "速度变化快慢的描述",
        "运动",
        "能量",
        "质量",
        "关系",
        "分解",
        "测量",
        "描述",
        "规律",
        "功率",
        "固体",
        "液体",
        "粒子",
        "温度",
        "变化",
        "合成",
    }


TERMS = {code: entities(n) for code, n in NODES.items()}
ALL_TERMS = set.union(*TERMS.values())
ALIEN = re.compile(
    r"数学|生物|英语|语文|政治|地理|历史|化学|天文课|日月食|星座|翻译|单词|导数|积分|数列|抛物线方程|函数单调|求导|氧化还原|离子方程|光合作用|细胞|DNA|作文|闲聊|你好|笑话|游戏|天气|歌曲|聊天|口算|纯计算",
    re.I,
)


def route(text, seed="", known=()):
    q = normalize(text)
    if not q or ALIEN.search(q) or re.fullmatch(r"[\d+\-*/×÷=().?？多少等于计算]+", q):
        return [], []
    first = filter_service.check_question(text, "物理", allow_contextual_short_followup=True)
    if (
        not first.allowed
        or filter_service.is_question_blocked(text, "物理")
        or first.reason == "basic_math_expression"
    ):
        return [], []
    matches = [(len(term), code, term) for code, terms in TERMS.items() for term in terms if term in q]
    if (
        not matches
        and len(q) <= 30
        and (
            re.fullmatch(
                r"(?:这[个题一步里]*)?(?:为什么|怎么做|没懂|这一步|不懂|为什么呢|然后呢|怎么算|如何分析|怎么理解|下一步呢|能再讲讲吗)[？?。]*",
                q,
            )
        )
    ):
        if not seed or ALIEN.search(seed):
            return [], []
        return (
            route(seed)
            if not known
            else (list(known), [t for t in sorted(ALL_TERMS) if t in normalize(seed)][:12])
        )
    ranked = sorted(matches, key=lambda x: (-x[0], -NODES[x[1]]["level"], x[1]))
    return list(dict.fromkeys(x[1] for x in ranked))[:3], list(dict.fromkeys(x[2] for x in ranked))[:12]


def source(db, uid, ref):
    validate("SARef", ref)
    conv = conversation(db, uid, ref["conversation_id"])
    msg = db.get(Message, ref["message_id"])
    require(
        msg
        and msg.conversation_id == conv.id
        and msg.role == MessageRole.ASSISTANT
        and msg.delivery_status == "completed",
        "not_found",
    )
    questions = db.scalars(
        select(Message)
        .where(
            Message.conversation_id == conv.id,
            Message.role == MessageRole.USER,
            Message.delivery_status == "completed",
            Message.turn_index <= msg.turn_index,
        )
        .order_by(Message.turn_index.desc(), Message.id.desc())
        .limit(6)
    ).all()
    require(questions and questions[0].turn_index == msg.turn_index, "not_found")
    seed = next((m.content for m in questions[1:] if route(m.content)[0]), "")
    ctx = context_row(db, conv.id)
    known = []
    if ctx:
        c = parse(ctx["public_json"])
        known = c["codes"]
        seed = c.get("stem_md", c.get("title", ""))
    question = questions[0].content
    codes, terms = route(question, seed, known)
    return codes, terms, question if route(question)[0] else seed, ctx


def threshold(kind):
    value = env(SIDES[kind][2])
    if re.fullmatch(r"0(?:\.\d+)?|1(?:\.0+)?", value):
        return float(value)
    return None


def score(a, b):
    require(len(a) == len(b) and len(a) > 1)
    for v in (a, b):
        require(all(math.isfinite(x) for x in v) and abs(math.fsum(float(x) ** 2 for x in v) - 1) < 1e-4)
    return math.fsum(float(x) * float(y) for x, y in zip(a, b, strict=True))


def index(kind, texts):
    embedder = vector_store_service.embedder
    vectors = embedder.embed_texts(texts or ["物理"])
    health = embedder.health_snapshot()
    require(
        health["loaded"]
        and health["backend"] == "sentence-transformers"
        and health["model"].split("/")[-1] == "bge-small-zh-v1.5",
        "disabled",
    )
    dim = len(vectors[0])
    for v in vectors:
        score(v, vectors[0])
    scope = sha(jcs([env("SCHOOL_ID"), health["model"], dim, sha(MANIFEST)]))
    cache_key = (kind, scope)
    if cache_key not in COLLECTIONS:
        COLLECTIONS[cache_key] = vector_store_service.integration_collection(SIDES[kind][1], scope, dim)
    return COLLECTIONS[cache_key], vectors


def apply_page(kind, page, after):
    prev = after
    validate("FeedResponse", page)
    rows = page["items"]
    for row in rows:
        require(row["seq"] > prev and (row["version"].startswith("anim:") == (kind == "animations")))
        prev = row["seq"]
        c = row["card"]
        if c:
            require(
                str(c.get("question_id", c.get("animation_id"))) == row["resource_id"]
                and row["version"] == c["version"]
            )
            require(not unsafe(jcs(c) + row["index_text"]) and row["index_text"].strip())
    require(page["next_after"] == prev and (not page["has_more"] or rows))
    if not rows:
        return
    collection, vectors = index(kind, [r["index_text"] for r in rows if r["card"]])
    it = iter(vectors)
    for row in rows:
        key = row["resource_id"]
        old = collection.get(ids=[key], include=["metadatas"])["metadatas"]
        if old and old[0]["seq"] >= row["seq"]:
            if row["card"]:
                next(it)
            continue
        if row["op"] == "delete":
            if old and old[0]["version"] == row["version"]:
                collection.delete(ids=[key])
        else:
            c = row["card"]
            meta = dict(
                seq=row["seq"],
                version=row["version"],
                card=jcs(c),
                terms=jcs(row["terms"]),
                school=env("SCHOOL_ID"),
                group_id=c.get("group_id") or "",
                child_key=c.get("child_key", ""),
            )
            collection.upsert(ids=[key], embeddings=[next(it)], metadatas=[meta])


async def sync():
    if not enabled() or not flag("RECOMMENDATIONS_ENABLED"):
        return
    for kind, (peer, _, _) in SIDES.items():
        if threshold(kind) is None:
            continue
        try:
            s = env("SCHOOL_ID")
            for _ in range(10):
                with SessionLocal() as db:
                    cursor = one(
                        db, "SELECT seq FROM integration_cursor WHERE school_id=:s AND kind=:k", s=s, k=kind
                    )
                after = cursor["seq"] if cursor else 0
                page = await wire.call(
                    peer,
                    kind + "/feed",
                    dict(subject="physics", school_id=s, after=after, limit=100),
                    "FeedResponse",
                )
                await asyncio.to_thread(apply_page, kind, page, after)
                with SessionLocal() as db, immediate(db):
                    execute(
                        db,
                        """INSERT INTO integration_cursor VALUES(:s,:k,:n) ON CONFLICT(school_id,kind) DO UPDATE SET seq=excluded.seq WHERE seq=:prev""",
                        s=s,
                        k=kind,
                        n=page["next_after"],
                        prev=after,
                    )
                if not page["has_more"]:
                    break
        except Exception:
            logger.warning("integration feed paused: %s", kind)


def candidates(kind, query, codes, terms, cutoff):
    collection, vectors = index(kind, [query])
    hit = collection.query(
        query_embeddings=vectors,
        n_results=30,
        where={"school": env("SCHOOL_ID")},
        include=["embeddings", "metadatas", "distances"],
    )
    ranks = []
    query_chapters = {chapter(code) for code in codes} - {None}
    for rid, v, m, d in zip(*(hit[k][0] for k in ("ids", "embeddings", "metadatas", "distances")), strict=True):
        similarity = score(vectors[0], v)
        require(abs(similarity - (1 - d)) <= 1e-4)
        if similarity < cutoff:
            continue
        card = parse(m["card"])
        chapters = {chapter(code) for code in card["codes"]} - {None}
        if not chapters.intersection(query_chapters):
            if (chapters and query_chapters) or not set(terms).intersection(parse(m["terms"])):
                continue
        ranks.append((-similarity, rid, m["version"]))
    return [dict(resource_id=r, version=v) for _, r, v in sorted(ranks)]


async def side(kind, query, codes, terms):
    minimum = threshold(kind)
    if minimum is None:
        return []
    try:
        items = await asyncio.to_thread(candidates, kind, query, codes, terms, minimum)
        if not items:
            return []
        request = validate(
            "Search",
            dict(school_id=env("SCHOOL_ID"), subject="physics", codes=codes, terms=terms, candidates=items),
        )
        result = await wire.call(SIDES[kind][0], kind + "/search", request, kind.title())
        allowed = {(i["resource_id"], i["version"]): n for n, i in enumerate(items)}
        seen = set()
        cards = []
        for c in result[kind]:
            rid = str(c.get("question_id", c.get("animation_id")))
            pair = rid, c["version"]
            require(pair in allowed and not unsafe(jcs(c)) and not ALIEN.search(jcs(c)))
            cards.append((allowed[pair], rid, c))
        out = []
        for _, rid, card in sorted(cards, key=lambda item: item[0]):
            group = ("group", card["group_id"]) if card.get("group_id") else ("id", rid)
            if group not in seen:
                out.append(card)
                seen.add(group)
        return out[:3]
    except Exception:
        logger.warning("integration search unavailable: %s", kind)
        return []


async def recommend(db, uid, ref):
    require(enabled() and flag("RECOMMENDATIONS_ENABLED"), "disabled")
    codes, terms, query, ctx = source(db, uid, ref)
    if not codes:
        return dict(questions=[], animations=[])
    if ctx:
        await checked_context(db, uid, ref["conversation_id"])
    db.commit()
    values = await asyncio.gather(*(side(k, query, codes, terms) for k in SIDES))
    return dict(zip(SIDES, values, strict=True))
