"""Same-origin browser surface and loopback-only signed exchange."""

import ipaddress
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from backend.config import get_settings
from backend.dependencies import DbSession, get_current_user
from backend.models.integration import execute, one
from backend.security import decode_token
from backend.services import integration_protocol as wire
from backend.services import integration_receipts as receipts
from backend.services import integration_service as link
from backend.services.integration_identity import session_identity, student, user_key
from backend.services.integration_protocol import (
    APP,
    HANDOFF,
    Fault,
    enabled,
    env,
    flag,
    jcs,
    parse,
    require,
    sha,
    validate,
)

router = APIRouter()
V1 = "/api/integration/v1"
HINT = "/api/chat/hints"
SECURE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


def failure(request, exc):
    return JSONResponse(exc.data, status_code=exc.status, headers=SECURE)


def valid_source_headers(request):
    return (
        len(request.headers.getlist("origin")) <= 1
        and request.headers.getlist("sec-fetch-site") in ([], ["same-origin"])
    )


class Boundary:
    def __init__(self, app):
        self.app = app
        self.proxies = [
            ipaddress.ip_network(cidr, strict=False) for cidr in get_settings().trusted_proxy_cidr_list
        ]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        p = scope["path"]
        internal = re.match(r"^/(?:studyagent/|physics/|edusimu/)?api/internal(?:/|$)", p, re.I)
        browser = p.startswith((V1, HINT))
        logout = p == "/api/auth/logout" and scope["method"] == "POST"
        if not (internal or browser or logout or p.startswith(("/api/auth/oidc", "/sso"))):
            return await self.app(scope, receive, send)
        request = Request(scope)
        if browser and not valid_source_headers(request):
            return await failure(request, Fault("origin_denied"))(scope, receive, send)
        bad_path = (
            scope.get("raw_path", p.encode()) != p.encode() or p.endswith("/") or bool(scope["query_string"])
        )
        try:
            peer = ipaddress.ip_address(request.client.host)
        except (ValueError, AttributeError):
            peer = None
        if browser and ("x-studyagent-entry" in request.headers):
            if (
                not peer
                or not any(peer in net for net in self.proxies)
                or request.headers.getlist("x-studyagent-entry") not in (["gateway"], ["direct"])
            ):
                return await failure(request, Fault("origin_denied"))(scope, receive, send)
        if browser:
            # Only a verified proxy may label its entry. Never infer the peer from XFF.
            entry = request.headers.get("x-studyagent-entry")
            scope["studyagent.trusted_read"] = entry == "gateway" or (
                entry is None and peer is not None and peer.is_loopback
            )
        if internal:
            local = scope.get("server")
            allowed = scope["scheme"] == "https"
            if local and scope["scheme"] == "http":
                try:
                    allowed = bool(wire.origin(f"http://{local[0]}:{local[1]}", True))
                except Fault:
                    allowed = False
            if (
                not allowed
                or not peer
                or not peer.is_loopback
                or p != HANDOFF
                or bad_path
                or request.method != "POST"
                or any(
                    k in request.headers
                    for k in (
                        "cookie",
                        "authorization",
                        "origin",
                        "referer",
                        "forwarded",
                        "x-real-ip",
                        "x-studyagent-entry",
                    )
                )
                or any(k.startswith(("sec-fetch-", "x-forwarded-")) for k in request.headers)
            ):
                return await failure(request, Fault("not_found"))(scope, receive, send)
        if browser and (bad_path or request.method == "OPTIONS"):
            return await failure(request, Fault("invalid_request"))(scope, receive, send)

        async def protect(message):
            if message["type"] == "http.response.start":
                from starlette.datastructures import MutableHeaders

                h = MutableHeaders(scope=message)
                h.update(SECURE)
                # A deferred logout may arrive after access expiration. Clear
                # browser grants even when the ordinary JWT dependency denied it.
                if (
                    logout
                    and message["status"] == 401
                    and request.headers.get("authorization", "").startswith("Bearer ")
                    and request.headers.get("origin") in (env("PUBLIC_ORIGIN"), env("DIRECT_ORIGIN"))
                ):
                    expired = Response()
                    for name in request.cookies:
                        if name in (link.EPOCH, link.FLOW) or (
                            name.startswith(link.PREFIX)
                            and wire.VALIDATORS["Uuid"].is_valid(name[len(link.PREFIX) :])
                        ):
                            link.cookie(expired, name)
                    for value in expired.headers.getlist("set-cookie"):
                        h.append("set-cookie", value)
                for k in list(h):
                    if k.startswith("access-control-"):
                        del h[k]
            await send(message)

        await self.app(scope, receive, protect)


async def read_bytes(request, limit):
    require(
        request.headers.getlist("content-type") == ["application/json"]
        and request.headers.getlist("content-encoding") in ([], ["identity"]),
        "unsupported_media",
    )
    data = bytearray()
    async for b in request.stream():
        require(len(data) + len(b) <= limit, "too_large")
        data.extend(b)
    return bytes(data)


@router.post(HANDOFF, include_in_schema=False)
async def handoffs(request: Request, db: DbSession):
    src = request.headers.get("x-integration-from")
    try:
        raw = await read_bytes(request, 8 * 1024 * 1024)
        nonce = wire.verify(request.headers, src, HANDOFF, raw)
    except Fault as exc:
        return failure(request, exc)
    try:
        wire.register_nonce(db, src, nonce)
        result = link.create_ticket(db, src, raw)
        status = 200
    except Fault as exc:
        result, status = exc.data, exc.status
    except Exception:
        result, status = Fault("internal_error").data, 500
    data = jcs(result).encode()
    return Response(
        data, status_code=status, headers=wire.headers(APP, src, HANDOFF, data, nonce, status, sha(raw))
    )


def auth(request, db, optional):
    require(len(request.headers.getlist("authorization")) <= 1, "invalid_request")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    try:
        if scheme.lower() == "bearer" and token:
            user = get_current_user(db, token)
            student(db, user.id, chat=False)
            return user.id, decode_token(token)
    except (HTTPException, ValueError):
        pass
    require(optional, "login_required")
    return None, {}


def same_origin(request):
    require(valid_source_headers(request) and request.headers.getlist("x-campus-request") == ["1"], "origin_denied")
    entry = request.headers.get("x-studyagent-entry")
    public = env("PUBLIC_ORIGIN")
    origins = request.headers.getlist("origin")
    if request.method != "GET":
        require(entry != "direct" and public and origins == [wire.origin(public)], "origin_denied")
    elif not origins and "sec-fetch-site" not in request.headers:
        # Plain HTTP may omit both browser signals. Pin the authority as well
        # as the socket entry. Authentication and ownership checks still follow.
        require(
            request.scope.get("studyagent.trusted_read") and public
            and request.headers.getlist("host") == [urlsplit(wire.origin(public)).netloc],
            "origin_denied",
        )
    elif origins:
        trusted = env("DIRECT_ORIGIN") if entry == "direct" else public
        require(trusted and origins == [wire.origin(trusted)], "origin_denied")
    if entry == "direct":
        require(env("DIRECT_ORIGIN") and env("DIRECT_ORIGIN") != public, "origin_denied")
    link.cookies(request)


@router.get(V1 + "/config")
@router.put(V1 + "/preference")
@router.post(V1 + "/recommendations")
@router.post(V1 + "/open")
@router.post(V1 + "/resume")
@router.post(V1 + "/handoffs/{handoff_id}/consume")
@router.get(V1 + "/navigation/{nav_id}")
@router.get(V1 + "/conversations/{conversation_id}/context")
@router.get(V1 + "/conversations/{conversation_id}/images/{asset_id}")
@router.get(HINT + "/clock")
@router.post(HINT + "/{hint_id}/shown")
async def browser(request: Request, db: DbSession):
    response = Response(headers=SECURE, media_type="application/json")
    try:
        same_origin(request)
        params = request.path_params
        op = request.url.path.split("/")[-1]
        uid, claims = auth(request, db, request.method == "POST" and op in ("consume", "resume"))
        u = user_key(uid)
        if request.method == "GET":
            require(not await request.body(), "invalid_request")
            body = None
        else:
            name = {
                "consume": "Consume",
                "open": "Open",
                "recommendations": "Recommend",
                "preference": "Preference",
                "resume": "Resume",
                "shown": "Shown",
            }[op]
            body = validate(name, parse(await read_bytes(request, 65536)))
        if "handoff_id" in params:
            data = await link.consume(db, request, response, uid, claims, params["handoff_id"], body)
        elif "nav_id" in params:
            row, where, expires, out = link.frame(db, params["nav_id"])
            require(row["user_key"] == u, "not_found")
            link.check_frozen(db, row, allowlist=False)
            session_identity(db, uid, claims, allowlist=False)
            link.conversation(db, uid, int(wire.path(where)[1]["c"]))
            data = dict(return_to=where if out else row["return_path"], expires_at=expires)
            if out and row["parent_id"]:
                link.check_parent(db, row["parent_id"], u, where, allowlist=False)
                response.headers["Link"] = "<" + V1 + "/navigation/" + row["parent_id"] + '>; rel="up"'
        elif "conversation_id" in params:
            raw_id = params["conversation_id"]
            require(re.fullmatch("[1-9][0-9]{0,15}", raw_id) and int(raw_id) < 2**53)
            cid = int(raw_id)
            session_identity(db, uid, claims)
            row = await link.checked_context(db, uid, cid)
            response.headers["ETag"] = '"' + row["nav_id"] + '"'
            require(request.headers.getlist("if-match") in ([], [response.headers["ETag"]]), "version_changed")
            if "asset_id" in params:
                image = one(
                    db,
                    "SELECT * FROM integration_image WHERE conversation_id=:c AND asset_id=:a",
                    c=cid,
                    a=validate("Id", params["asset_id"]),
                )
                require(image and sha(image["data"]) == image["sha256"], "not_found")
                return Response(
                    image["data"], media_type=image["mime"], headers={**SECURE, "ETag": response.headers["ETag"]}
                )
            data = validate("Context", dict(context=parse(row["public_json"])))
        elif op == "resume":
            n = body["nav_id"] or body["back_id"]
            row = expires = None
            if n:
                row, where, expires, out = link.frame(db, n)
                require(out == bool(body["back_id"]) and where == body["target_path"], "state_invalid")
                link.check_frozen(db, row, allowlist=False)
                require(row["user_key"] != u, "invalid_transition")
            else:
                require(not uid, "invalid_transition")
            data = dict(resume=link.new_flow(db, request, response, row=row, expiry=expires, **body))
        elif op == "config":
            active = False
            if enabled():
                try:
                    session_identity(db, uid, claims)
                    active = True
                except Fault:
                    pass
            pref = one(db, "SELECT auto_expand FROM integration_preference WHERE user_key=:u", u=u)
            handoff = active and flag("HANDOFF_ENABLED")
            data = dict(
                enabled=active,
                practice=False,
                recommendations=handoff and flag("RECOMMENDATIONS_ENABLED"),
                ask=handoff,
                receipts=active and flag("RECEIPTS_ENABLED"),
                auto_expand=bool(pref and pref["auto_expand"]),
            )
            if active and link.bridge(request) and link.EPOCH not in link.cookies(request):
                link.cookie(response, link.EPOCH, wire.opaque(), None)
        elif "hint_id" in params:
            data = receipts.shown(db, uid, params["hint_id"], body)
        else:
            require(enabled(), "disabled")
            session_identity(db, uid, claims)
            if op == "preference":
                execute(
                    db,
                    "INSERT INTO integration_preference VALUES(:u,:a) ON CONFLICT(user_key) DO UPDATE SET auto_expand=excluded.auto_expand",
                    u=u,
                    a=int(body["auto_expand"]),
                )
                db.commit()
                data = body
            elif op == "open":
                data = await link.open_link(db, request, response, uid, claims, body)
                response.headers["Content-Location"] = wire.origin(env("PUBLIC_ORIGIN")) + "/studyagent/student"
            elif op == "recommendations":
                from backend.services.integration_search import recommend

                data = await recommend(db, uid, body["source"])
            elif op == "clock":
                data = receipts.clock(db, uid)
            else:
                raise Fault("not_found")
    except Fault as exc:
        data = exc.data
        response.status_code = exc.status
        if exc.code in ("handoff_expired", "handoff_used", "resource_withdrawn") and "handoff_id" in params:
            stored = one(
                db, "SELECT nav_id FROM integration_handoff WHERE ticket_hash=:h", h=sha(params["handoff_id"])
            )
            if stored:
                link.cookie(response, link.PREFIX + stored["nav_id"])
    except Exception:
        db.rollback()
        return failure(request, Fault("internal_error"))
    response.body = jcs(data).encode()
    response.headers["Content-Length"] = str(len(response.body))
    return response
