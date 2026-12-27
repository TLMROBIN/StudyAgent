"""Closed v1 wire protocol, canonical JSON and authenticated peer transport."""

import base64
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import ssl
import time
import unicodedata
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import httpx
from jsonschema import Draft202012Validator, FormatChecker, validators

from backend.config import get_settings
from backend.models.integration import execute, immediate

APP = "studyagent"
HANDOFF = "/api/internal/v1/handoffs"
STUDENT = "/studyagent/student"
SCHEMA = json.loads((Path(__file__).parents[1] / "data/integration_v1.schema.json").read_bytes())
DEFS = SCHEMA["$defs"]
Strict = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", lambda _, n: type(n) is int),
)
VALIDATORS = {k: Strict({**SCHEMA, "$ref": "#/$defs/" + k}, format_checker=FormatChecker()) for k in DEFS}
STATUS = {
    code: status
    for status, codes in {
        400: "invalid_request state_invalid",
        413: "too_large",
        415: "unsupported_media",
        422: "invalid_field",
        401: "login_required sso_expired bad_signature clock_skew nonce_replayed",
        403: "forbidden origin_denied identity_unbound subject_denied service_denied",
        404: "not_found disabled",
        409: "identity_mismatch idempotency_conflict invalid_transition version_changed handoff_used",
        410: "handoff_expired flow_expired resource_withdrawn",
        429: "rate_limited",
        500: "internal_error",
        502: "upstream_error",
        503: "unavailable",
        504: "upstream_timeout",
    }.items()
    for code in codes.split()
}


class Fault(Exception):
    def __init__(self, code, resume=None):
        super().__init__(code)
        self.code = code
        self.status = STATUS[code]
        self.data = {
            "error": code,
            "message": {
                "login_required": "请确认本人身份继续",
                "identity_mismatch": "请重新确认本人身份",
                "identity_unbound": "请先从学校中控打开一次目标应用完成首次确认，之后即可免登互通",
                "sso_expired": "请从学校中控重新打开",
                "resource_withdrawn": "资源已撤回",
                "handoff_expired": "链接已过期，请回原页重新打开",
                "version_changed": "内容已更新，请刷新页面",
            }.get(code, "暂时无法打开，请返回原页。"),
            "resume": resume,
        }


def require(condition, code="invalid_field"):
    if not condition:
        raise Fault(code)


def now():
    return time.time_ns() // 1_000_000


def env(key):
    return os.getenv("INTEGRATION_" + key, "")


def flag(key="ENABLED"):
    return env(key) == "1"


def sha(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def opaque():
    return secrets.token_urlsafe(32)


def key(name):
    value = env(name)
    require(re.fullmatch(DEFS["Opaque"]["pattern"], value), "disabled")
    require(value not in (get_settings().jwt_secret_key, get_settings().oidc_client_secret), "disabled")
    require(
        sum(value == env(k) for k in ("LOCAL_KEY", "HSP_STUDYAGENT_KEY", "EDUSIMU_STUDYAGENT_KEY")) == 1,
        "disabled",
    )
    return base64.urlsafe_b64decode(value + "=")


def local_key():
    return key("LOCAL_KEY")


def _pairs(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "invalid_request")
    return result


def _strict(x, field="", depth=0):
    require(depth < 40)
    if isinstance(x, str):
        require(
            unicodedata.is_normalized("NFC", x) and not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\ud800-\udfff]", x)
        )
        if "\n" in x:
            require(
                field.endswith(("_md", "_html"))
                or field
                in {
                    "markdown",
                    "answer",
                    "child_key",
                    "child_label",
                    "summary",
                    "student_answer",
                    "index_text",
                    "likely_misconception",
                    "anchor",
                }
            )
    elif isinstance(x, dict):
        for k, v in x.items():
            _strict(k, depth=depth + 1)
            _strict(v, k, depth + 1)
    elif isinstance(x, list):
        for v in x:
            _strict(v, field, depth + 1)
    elif type(x) is int:
        require(abs(x) < 2**53)
    elif type(x) is float:
        require(math.isfinite(x) and depth and field != "v" and field != "version")


def parse(raw):
    try:
        value = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw, object_pairs_hook=_pairs)
        _strict(value)
        return value
    except (ValueError, RecursionError, OverflowError):
        raise Fault("invalid_request") from None


def jcs(x):
    if isinstance(x, dict):
        return (
            "{" + ",".join(jcs(k) + ":" + jcs(x[k]) for k in sorted(x, key=lambda s: s.encode("utf-16be"))) + "}"
        )
    if isinstance(x, list):
        return "[" + ",".join(map(jcs, x)) + "]"
    if type(x) is float:
        require(math.isfinite(x))
        if x == 0:
            return "0"
        if 1e-6 <= abs(x) < 1e21:
            return format(Decimal(repr(x)), "f").removesuffix(".0")
        return repr(x).replace("e-0", "e-")
    return json.dumps(x, ensure_ascii=False, allow_nan=False)


def validate(name, value):
    _strict(value)
    require(VALIDATORS[name].is_valid(value))
    if name == "Path":
        path(value)
    if name == "Date":
        date.fromisoformat(value)
    if name == "Create":
        require(value["nav_id"] == value["request_id"])
        if value["proof_hash"]:
            require(value["proof_expires_ms"] == value["issued_ms"] + 120000)
        check_source(value["source"], value["return_to"])
    if name == "Consume":
        require(value["consume_id"] == value["nav_id"])
    if name == "Open":
        check_source(value["source"], value["return_to"])
    if name in {"Consume", "Resume", "Flow"}:
        path(value["target_path"])
    if name in {"Consume", "Consumed", "Navigation"}:
        path(value["return_to"], True)
    if name == "Receipt" and value["earliest_ms"] is not None:
        require(value["earliest_ms"] <= value["latest_ms"] <= value["received_ms"])
    return value


def path(p, returning=False):
    require(isinstance(p, str) and len(p.encode()) <= 1536 and VALIDATORS["Path"].is_valid(p))
    base, _, anchor = p.partition("#")
    require(not anchor or re.fullmatch(r"msg-[1-9][0-9]*|q-[A-Za-z0-9_-]{1,128}", anchor))
    if anchor.startswith("msg-"):
        require(len(anchor) <= 20 and int(anchor[4:]) < 2**53)
    route, _, query = base.partition("?")
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict")
    except ValueError:
        raise Fault("invalid_field") from None
    d = dict(pairs)
    require(len(pairs) == len(d) and all(v for k, v in pairs))
    require(
        p == route + ("?" + urlencode(pairs, quote_via=quote) if pairs else "") + ("#" + anchor if anchor else "")
    )
    if route == STUDENT:
        require(
            (not d and not returning)
            or (list(d) == ["c"] and re.fullmatch("[1-9][0-9]{0,15}", d["c"]) and int(d["c"]) < 2**53)
        )
    elif route.startswith("/edusimu/animations/"):
        require(
            not d
            and re.fullmatch(r"/edusimu/animations/[1-9][0-9]{0,15}", route)
            and int(route.split("/")[-1]) < 2**53
        )
    else:
        require(route == "/physics/app")
        if d:
            k, v = pairs[0]
            rest = dict(pairs[1:])
            if k == "module":
                require(v in ("home", "today", "wrong", "history", "bank", "drill"))
                require(not rest or v in ("bank", "wrong", "drill"))
                require("search" not in rest)
                for f in ("page", "page_size"):
                    if f in rest:
                        require(re.fullmatch("[1-9][0-9]{0,15}", rest[f]))
                        rest[f] = int(rest[f])
                validate("NavFilters", rest)
            else:
                require(k in ("trial", "practice") or (not returning and k == "start_question" and not rest))
                validate("Id", v)
                require(rest.pop("back", "today") == "today")
                if "queue" in rest:
                    require(k == "practice")
                    ids = rest.pop("queue").split(",")
                    require(len(ids) <= 30 and len(set(ids)) == len(ids))
                    for item in ids:
                        validate("Id", item)
                require(not rest)
    return route, d, anchor


def check_source(ref, p):
    route, d, anchor = path(p, True)
    if ref["kind"] == "chat":
        require(
            route == STUDENT
            and d["c"] == str(ref["conversation_id"])
            and anchor in ("", "msg-" + str(ref["message_id"]))
        )
    elif ref["kind"] == "animation":
        require(route == f"/edusimu/animations/{ref['animation_id']}")
    else:
        require(route == "/physics/app")
        if "trial" in d:
            require(ref.get("trial_id") == d["trial"])
        if "practice" in d:
            require(ref.get("wrong_id") == d["practice"])


def origin(value, internal=False):
    try:
        u = urlsplit(value)
        host = u.hostname
        port = u.port
        require(
            u.scheme in {"http", "https"}
            and host
            and re.fullmatch(r"[a-z0-9.-]+", host)
            and value == u.scheme + "://" + host + (":" + str(port) if port else ""),
            "disabled",
        )
        if internal and u.scheme == "http":
            addr = ipaddress.IPv4Address(host)
            require(
                flag("ALLOW_INTRANET_HTTP")
                and port
                and value in env("HTTP_ORIGINS").split(",")
                and any(
                    addr in ipaddress.ip_network(n)
                    for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
                ),
                "disabled",
            )
        return value
    except ValueError:
        raise Fault("disabled") from None


def enabled():
    try:
        return _configured()
    except Fault:
        return False


def _configured():
    keys = env("USER_KEYS").split(",")
    if flag("ALLOW_INTRANET_HTTP"):
        for endpoint in env("HTTP_ORIGINS").split(","):
            require(endpoint.startswith("http://") and origin(endpoint, True), "disabled")
    for option in ("HSP_BASE_URL", "EDUSIMU_BASE_URL"):
        if env(option):
            origin(env(option), True)
    return bool(
        flag()
        and os.getenv("INTEGRATION_ENABLED_SUBJECTS", "physics") == "physics"
        and all(
            env(k) in ("", "0", "1")
            for k in (
                "RECOMMENDATIONS_ENABLED",
                "RECEIPTS_ENABLED",
                "HANDOFF_ENABLED",
                "CAMPUS_BRIDGE_ENABLED",
                "ALLOW_INTRANET_HTTP",
            )
        )
        and (keys == ["*"] or (len(set(keys)) == len(keys) and all(VALIDATORS["Uuid"].is_valid(k) for k in keys)))
        and VALIDATORS["Id"].is_valid(env("SCHOOL_ID"))
        and origin(env("PUBLIC_ORIGIN"))
    )


def prf(secret, label, *fields):
    return encode(hmac.digest(secret, jcs([label, *fields]).encode(), "sha256"))


def ticket(row):
    return prf(
        local_key(),
        "ticket-v1",
        row["source_app"],
        APP,
        row["request_id"],
        row["nav_id"],
        row["issued_ms"],
        row["body_hash"],
    )


def signature(secret, src, dst, stamp, nonce, route, body, status=None, request_hash=None):
    directional = hmac.digest(secret, f"v1/{src}/{dst}".encode(), "sha256")
    fields = [src, dst, str(stamp), nonce]
    fields += ["POST", route, ""] if status is None else ["RESPONSE", route, str(status), request_hash]
    return hmac.digest(directional, "\n".join([*fields, sha(body)]).encode(), "sha256").hex()


def headers(src, dst, route, raw, nonce, status=None, request_hash=None):
    t = str(now() // 1000)
    secret = key((dst if src == APP else src).upper() + "_STUDYAGENT_KEY")
    return {
        "Content-Type": "application/json",
        "X-Integration-From": src,
        "X-Integration-To": dst,
        "X-Integration-Time": t,
        "X-Integration-Nonce": nonce,
        "X-Integration-Signature": signature(secret, src, dst, t, nonce, route, raw, status, request_hash),
    }


def verify(h, src, route, raw, status=None, request_hash=None, expected_nonce=None):
    def field(name):
        values = h.get_list(name) if hasattr(h, "get_list") else h.getlist(name)
        require(len(values) == 1, "bad_signature")
        return values[0]

    require(
        src in ("hsp", "edusimu") and field("X-Integration-From") == src and field("X-Integration-To") == APP,
        "service_denied",
    )
    require(field("Content-Type").lower() == "application/json", "unsupported_media")
    require("Content-Encoding" not in h or field("Content-Encoding") == "identity", "unsupported_media")
    t, nonce, digest = [field("X-Integration-" + s) for s in ("Time", "Nonce", "Signature")]
    require(re.fullmatch("[1-9][0-9]{0,15}", t) and abs(int(t) - now() // 1000) <= 60, "clock_skew")
    require(
        VALIDATORS["Opaque"].is_valid(nonce) and (not expected_nonce or nonce == expected_nonce), "bad_signature"
    )
    expected = signature(
        key(src.upper() + "_STUDYAGENT_KEY"), src, APP, t, nonce, route, raw, status, request_hash
    )
    require(VALIDATORS["Hash"].is_valid(digest) and hmac.compare_digest(expected, digest), "bad_signature")
    return nonce


def register_nonce(db, src, nonce):
    with immediate(db):
        stamp = now()
        execute(db, "DELETE FROM integration_nonce WHERE expires_ms<=:stamp", stamp=stamp)
        require(
            execute(
                db,
                "INSERT OR IGNORE INTO integration_nonce VALUES(:src,:nonce,:expires)",
                src=src,
                nonce=nonce,
                expires=stamp + 121000,
            ).rowcount
            == 1,
            "nonce_replayed",
        )


async def call(peer, operation, body, result):
    require(
        peer in {"hsp", "edusimu"}
        and operation
        in {
            "handoffs",
            "contexts/check",
            "questions/feed",
            "questions/search",
            "animations/feed",
            "animations/search",
            "hints/shown",
        },
        "service_denied",
    )
    route = "/api/internal/v1/" + operation
    base = origin(env(peer.upper() + "_BASE_URL"), True)
    raw = (body if isinstance(body, str) else jcs(body)).encode()
    require(len(raw) <= (8 * 1024 * 1024 if operation == "handoffs" else 65536), "too_large")
    nonce = opaque()
    signed = headers(APP, peer, route, raw, nonce)
    signed["Accept-Encoding"] = "identity"
    ca = env("CA_FILE")
    require(not ca or Path(ca).is_absolute(), "disabled")
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(1.5, connect=0.8),
            trust_env=False,
            verify=ssl.create_default_context(cafile=ca or None),
            follow_redirects=False,
        ) as client:
            async with client.stream("POST", base + route, content=raw, headers=signed) as response:
                data = bytearray()
                async for part in response.aiter_raw():
                    data.extend(part)
                    require(len(data) <= (4194304 if result == "FeedResponse" else 65536), "upstream_error")
                status = response.status_code
                verify(response.headers, peer, route, data, status, sha(raw), nonce)
                value = parse(bytes(data))
                validate(result if status == 200 else "Error", value)
                if status != 200:
                    require(STATUS[value["error"]] == status, "upstream_error")
    except httpx.TimeoutException:
        raise Fault("upstream_timeout") from None
    except (Fault, httpx.HTTPError, OSError, ValueError):
        raise Fault("upstream_error") from None
    if status != 200:
        raise Fault(value["error"])
    return value
